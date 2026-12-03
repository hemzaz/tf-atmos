"""Tests for check-domains.py (stdlib only): python3 -m unittest discover -s workflows/scripts/common"""
import contextlib
import copy
import importlib.util
import io
import json
import pathlib
import sys
import unittest
from unittest import mock

_spec = importlib.util.spec_from_file_location(
    "check_domains", pathlib.Path(__file__).with_name("check-domains.py")
)
check_domains = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_domains)

DOMAIN = "staging.fnx.example.com"


def instance(component, variables, **metadata):
    return {"metadata": {"component": component, **metadata}, "vars": variables}


def dns(records=None, **metadata):
    return instance(
        "dns",
        {
            "zones": {
                "main": {"name": DOMAIN},
                "services": {"name": f"services.{DOMAIN}", "parent_zone": "main"},
            },
            "records": records or {},
        },
        **metadata,
    )


def acm(zone_id, *domains, method="DNS"):
    certs = {
        f"cert{i}": {"domain_name": domain, "subject_alternative_names": sans, "validation_method": method}
        for i, (domain, sans) in enumerate(domains)
    }
    return instance("acm", {"zone_id": zone_id, "dns_domains": certs})


def stacks_with(**components):
    return {"s1": {"components": {"terraform": {"network/main": dns(), **components}}}}


class CheckDomainsTest(unittest.TestCase):
    def assert_result(self, stacks, errors=(), warnings=()):
        got_errors, got_warnings = check_domains.check(stacks)
        self.assertEqual(len(got_errors), len(errors), got_errors)
        for error, fragment in zip(got_errors, errors):
            self.assertIn(fragment, error)
        self.assertEqual(len(got_warnings), len(warnings), got_warnings)
        for warning, fragment in zip(got_warnings, warnings):
            self.assertIn(fragment, warning)

    def test_in_zone(self):
        self.assertTrue(check_domains.in_zone(DOMAIN, DOMAIN))
        self.assertTrue(check_domains.in_zone(f"*.{DOMAIN}", DOMAIN))
        self.assertTrue(check_domains.in_zone(f"Api.{DOMAIN}.", DOMAIN + "."))
        self.assertFalse(check_domains.in_zone(f"api{DOMAIN}", DOMAIN))
        self.assertFalse(check_domains.in_zone("fnx.example.com", DOMAIN))

    def test_dns_records_inside_their_zone_pass(self):
        records = {
            "apex": {"zone_name": "main", "name": DOMAIN},
            "www": {"zone_name": "main", "name": f"www.{DOMAIN}"},
            "api": {"zone_name": "services", "name": f"api.services.{DOMAIN}."},
        }
        self.assert_result({"s1": {"components": {"terraform": {"network/main": dns(records)}}}})

    def test_dns_record_outside_its_zone_fails(self):
        records = {"www": {"zone_name": "services", "name": f"www.{DOMAIN}"}}
        stacks = {"s1": {"components": {"terraform": {"network/main": dns(records)}}}}
        self.assert_result(stacks, errors=["record www (zone services): www.staging.fnx.example.com is not in its zone (services."])

    def test_dns_record_with_unknown_zone_fails(self):
        records = {"www": {"zone_name": "nope", "name": f"www.{DOMAIN}"}}
        stacks = {"s1": {"components": {"terraform": {"network/main": dns(records)}}}}
        self.assert_result(stacks, errors=["zone_name 'nope' is not a key of zones"])

    def test_acm_names_inside_referenced_zone_pass(self):
        cert = acm("!terraform.state network/main .zone_ids.main", (f"*.{DOMAIN}", [DOMAIN, f"*.api.{DOMAIN}"]))
        self.assert_result(stacks_with(**{"acm/main": cert}))

    def test_acm_two_certificates_are_each_checked(self):
        cert = acm(
            "!terraform.state network/main .zone_ids.services",
            (f"api.services.{DOMAIN}", []),
            (f"assets.{DOMAIN}", []),
        )
        self.assert_result(
            stacks_with(**{"acm/services": cert}),
            errors=["certificate cert1: assets.staging.fnx.example.com is not in its zone ("],
        )

    def test_acm_double_prefixed_domain_fails(self):
        # The pre-fix staging shape: domain_name staging.example.com behind an
        # extra "staging." prefix, validated in the staging.fnx.example.com zone.
        cert = acm(
            "!terraform.state network/main .zone_ids.main",
            ("*.staging.staging.example.com", ["staging.staging.example.com"]),
        )
        self.assert_result(
            stacks_with(**{"acm/main": cert}),
            errors=["*.staging.staging.example.com is not in", "staging.staging.example.com is not in"],
        )

    def test_email_validated_certificate_is_not_checked(self):
        cert = acm("!terraform.state network/main .zone_ids.main", ("other.example.org", []), method="EMAIL")
        self.assert_result(stacks_with(**{"acm/main": cert}))

    def test_quoted_and_cross_stack_references_resolve(self):
        quoted = acm("!terraform.state network/main '.zone_ids[\"main\"]'", (f"*.{DOMAIN}", []))
        cross = acm("!terraform.state network/main s1 .zone_ids.services", (f"x.{DOMAIN}", []))
        stacks = stacks_with(**{"acm/main": quoted})
        stacks["s2"] = {"components": {"terraform": {"acm/cross": cross}}}
        self.assert_result(stacks, errors=["s2: acm/cross certificate cert0: x.staging.fnx.example.com is not in"])

    def test_unresolvable_references_fail(self):
        for zone_id, fragment in [
            ("!terraform.state network/main .zone_ids", "does not read .zone_ids.<key>"),
            ("!terraform.state network/main .zone_ids.nope", "has no zone 'nope'"),
            ("!terraform.state network/nope .zone_ids.main", "which does not exist"),
            ("!terraform.state acm/other .zone_ids.main", "not a dns instance"),
        ]:
            with self.subTest(zone_id=zone_id):
                stacks = stacks_with(**{"acm/main": acm(zone_id, (f"*.{DOMAIN}", []))})
                stacks["s1"]["components"]["terraform"]["acm/other"] = acm("Z1", ("a.example.com", []))
                self.assert_result(
                    stacks, errors=[fragment], warnings=["acm/other: zone_id 'Z1' is a literal zone id"]
                )

    def test_literal_zone_id_is_a_warning(self):
        cert = acm("Z1234567890EXAMPLE", ("*.example.com", []))
        self.assert_result(stacks_with(**{"acm/main": cert}), warnings=["is a literal zone id"])

    def test_apigateway_domain_is_checked_against_its_zone(self):
        good = instance("apigateway", {"domain_name": f"api.{DOMAIN}", "zone_id": "!terraform.state network/main .zone_ids.main"})
        bad = instance("apigateway", {"domain_name": "api.example.com", "zone_id": "!terraform.state network/main .zone_ids.main"})
        no_zone = instance("apigateway", {"domain_name": "api.example.com", "zone_id": None})
        self.assert_result(
            stacks_with(**{"apigateway/good": good, "apigateway/bad": bad, "apigateway/none": no_zone}),
            errors=["apigateway/bad domain_name: api.example.com is not in its zone (staging.fnx.example.com)"],
        )

    def test_name_owned_by_a_more_specific_public_zone_fails(self):
        # data.services.<domain> is the apex of its own zone: an ACM validation
        # record for it in the services zone is shadowed once data is delegated.
        services = dns()
        services["vars"]["zones"]["data"] = {"name": f"data.services.{DOMAIN}", "parent_zone": "services"}
        cert = acm(
            "!terraform.state network/main .zone_ids.services",
            (f"*.services.{DOMAIN}", [f"api.services.{DOMAIN}", f"data.services.{DOMAIN}"]),
        )
        stacks = {"s1": {"components": {"terraform": {"network/main": services, "acm/services": cert}}}}
        self.assert_result(
            stacks,
            errors=[
                "data.services.staging.fnx.example.com is in services.staging.fnx.example.com but belongs to "
                "the more specific public zone data.services.staging.fnx.example.com (network/main zone data)"
            ],
        )

    def test_record_in_a_private_zone_is_not_shadowed_by_a_public_one(self):
        zones = {
            "main": {"name": DOMAIN},
            "internal": {"name": f"internal.{DOMAIN}", "vpc_associations": ["vpc-1"]},
            "public_db": {"name": f"db.internal.{DOMAIN}", "parent_zone": "main"},
        }
        records = {
            "db": {"zone_name": "internal", "name": f"db.internal.{DOMAIN}"},
            "shadowed": {"zone_name": "main", "name": f"x.db.internal.{DOMAIN}"},
        }
        stacks = {"s1": {"components": {"terraform": {
            "network/main": instance("dns", {"zones": zones, "records": records}),
        }}}}
        self.assert_result(stacks, errors=["record shadowed (zone main): x.db.internal.staging.fnx.example.com is in"])

    # --- delegation -------------------------------------------------------

    @staticmethod
    def two_instances(ns_records=None, child_zone=None):
        """network/main (zone main = DOMAIN) and network/services (zone services below it)."""
        main = instance("dns", {"zones": {"main": {"name": DOMAIN}}, "records": ns_records or {}})
        services = instance(
            "dns", {"zones": {"services": child_zone or {"name": f"services.{DOMAIN}"}}, "records": {}}
        )
        return {"s1": {"components": {"terraform": {"network/main": main, "network/services": services}}}}

    def ns(self, records, name=f"services.{DOMAIN}"):
        return {"services_delegation": {"zone_name": "main", "name": name, "type": "NS", "records": records}}

    def test_subzone_delegated_by_ns_record_passes(self):
        stacks = self.two_instances(self.ns("!terraform.state network/services .zone_name_servers.services"))
        self.assert_result(stacks)

    def test_ds_record_at_a_delegated_subzone_apex_passes(self):
        # DNSSEC: the child's DS record lives in the parent, at the delegation point.
        records = self.ns("!terraform.state network/services .zone_name_servers.services")
        ds = {"zone_name": "main", "name": f"services.{DOMAIN}", "type": "DS", "records": ["1 13 2 AB"]}
        self.assert_result(self.two_instances({**records, "services_ds": ds}))
        a = {**ds, "type": "A"}
        self.assert_result(
            self.two_instances({**records, "services_a": a}), errors=["belongs to the more specific public zone"]
        )

    def test_undelegated_subzone_fails(self):
        self.assert_result(
            self.two_instances(),
            errors=[
                "network/services zone services (services.staging.fnx.example.com) is not delegated from its parent "
                "zone staging.fnx.example.com (network/main zone main): add an NS record there whose records are "
                "`!terraform.state network/services .zone_name_servers.services`"
            ],
        )

    def test_ns_record_must_read_the_child_zones_name_servers(self):
        for records in (
            ["ns-1.awsdns-01.org"],
            "!terraform.state network/services .zone_name_servers.other",
            "!terraform.state network/services .zone_ids.services",
            "!terraform.state network/main .zone_name_servers.main",
        ):
            with self.subTest(records=records):
                self.assert_result(
                    self.two_instances(self.ns(records)),
                    errors=["NS record network/main services_delegation must read"],
                )

    def test_ns_record_for_another_name_does_not_delegate(self):
        stacks = self.two_instances(
            self.ns("!terraform.state network/services .zone_name_servers.services", name=f"x.{DOMAIN}")
        )
        self.assert_result(stacks, errors=["is not delegated from its parent zone"])

    def test_parent_zone_must_name_the_closest_public_parent(self):
        wrong = {"name": f"services.{DOMAIN}", "parent_zone": "main"}  # main is in network/main
        self.assert_result(
            self.two_instances(child_zone=wrong),
            errors=["parent_zone 'main', but its parent zone is staging.fnx.example.com (network/main zone main)"],
        )
        top = instance("dns", {"zones": {"main": {"name": DOMAIN, "parent_zone": "x"}}})
        self.assert_result(
            {"s1": {"components": {"terraform": {"network/main": top}}}},
            errors=["parent_zone 'x' but no public zone of the stack is above it"],
        )

    def test_private_subzone_needs_no_delegation(self):
        stacks = self.two_instances(child_zone={"name": f"services.{DOMAIN}", "vpc_associations": ["vpc-1"]})
        self.assert_result(stacks)

    # --- robustness -------------------------------------------------------

    def test_null_entries_are_skipped(self):
        network = instance("dns", {"zones": {"main": {"name": DOMAIN}, "gone": None}, "records": {"x": None}})
        cert = instance("acm", {"zone_id": "!terraform.state network/main .zone_ids.main", "dns_domains": {"c": None}})
        stacks = {"s1": {"components": {"terraform": {"network/main": network, "acm/main": cert}}}}
        self.assert_result(stacks)

    def test_zone_id_reading_a_disabled_dns_instance_fails(self):
        stacks = stacks_with(**{"acm/main": acm("!terraform.state network/off .zone_ids.main", (f"*.{DOMAIN}", []))})
        stacks["s1"]["components"]["terraform"]["network/off"] = dns(enabled=False)
        self.assert_result(stacks, errors=["reads network/off, which is abstract or disabled"])

    # --- apigateway certificates -----------------------------------------

    def api_stacks(self, domain, certificate_arn="!terraform.state acm/main .certificate_arns.cert0"):
        cert = acm("!terraform.state network/main .zone_ids.main", (f"*.{DOMAIN}", [DOMAIN]))
        api = instance("apigateway", {"domain_name": domain, "certificate_arn": certificate_arn})
        return stacks_with(**{"acm/main": cert, "apigateway/main": api})

    def test_covers(self):
        self.assertTrue(check_domains.covers("*.example.com", "api.example.com"))
        self.assertTrue(check_domains.covers("api.example.com", "API.example.com."))
        self.assertFalse(check_domains.covers("*.example.com", "a.b.example.com"))
        self.assertFalse(check_domains.covers("*.example.com", "example.com"))
        self.assertFalse(check_domains.covers("example.com", "api.example.com"))

    def test_certificate_covering_the_domain_passes(self):
        self.assert_result(self.api_stacks(f"api.{DOMAIN}"))  # the wildcard
        self.assert_result(self.api_stacks(DOMAIN))  # the apex SAN

    def test_certificate_not_covering_the_domain_fails(self):
        self.assert_result(
            self.api_stacks(f"api.services.{DOMAIN}"),
            errors=[
                "apigateway/main: certificate acm/main cert0 (*.staging.fnx.example.com, staging.fnx.example.com) "
                "does not cover domain_name api.services.staging.fnx.example.com"
            ],
        )

    def test_certificate_reference_must_resolve(self):
        for arn, fragment in [
            ("!terraform.state acm/main .certificate_arns.nope", "acm/main has no certificate 'nope'"),
            ("!terraform.state acm/none .certificate_arns.cert0", "which does not exist"),
            ("!terraform.state network/main .certificate_arns.cert0", "not a acm instance"),
            ("!terraform.state acm/main .certificate_arns", "does not read .certificate_arns.<key>"),
        ]:
            with self.subTest(arn=arn):
                self.assert_result(self.api_stacks(f"api.{DOMAIN}", arn), errors=[fragment])

    def test_literal_certificate_arn_is_a_warning(self):
        self.assert_result(
            self.api_stacks(f"api.{DOMAIN}", "arn:aws:acm:us-east-1:1:certificate/x"),
            warnings=[
                "apigateway/main: certificate_arn 'arn:aws:acm:us-east-1:1:certificate/x' is a literal certificate ARN; "
                "domain_name api.staging.fnx.example.com is not checked against it"
            ],
        )

    def test_no_certificate_arn_is_no_warning(self):
        for arn in (None, ""):
            with self.subTest(arn=arn):
                self.assert_result(self.api_stacks(f"api.{DOMAIN}", arn))

    def test_missing_zone_message_names_zone_id_once(self):
        stacks = stacks_with(**{"acm/main": acm("!terraform.state network/main .zone_ids.nope", (f"*.{DOMAIN}", []))})
        errors, _ = check_domains.check(stacks)
        self.assertEqual(
            errors, ["s1: acm/main: zone_id reads network/main .zone_ids.nope, but network/main has no zone 'nope'"]
        )

    def test_abstract_and_disabled_instances_are_skipped(self):
        outside = {"www": {"zone_name": "main", "name": "www.example.org"}}
        stacks = {
            "s1": {
                "components": {
                    "terraform": {
                        "dns": dns(outside, type="abstract"),
                        "network/off": dns(outside, enabled=False),
                    }
                }
            }
        }
        self.assert_result(stacks)

    # A DR certificate with process_domain_validation_options false (the
    # fnx-ue2-prod acm/main shape) waits on its primary's record.
    @staticmethod
    def dr_stacks(primary_sans=(DOMAIN, f"*.api.{DOMAIN}"), depends=True, dr_account="prod"):
        primary = acm("!terraform.state network/main .zone_ids.main", (f"*.{DOMAIN}", list(primary_sans)))
        primary["settings"] = {"environment": {"account": "prod"}}
        dr = instance("acm", {"zone_id": "", "dns_domains": {
            "api": {"domain_name": f"api.{DOMAIN}", "validation_method": "DNS", "process_domain_validation_options": False},
        }})
        dr["settings"] = {"environment": {"account": dr_account}}
        if depends:
            dr["dependencies"] = {"components": [{"component": "acm/main", "stack": "s1"}]}
        stacks = stacks_with(**{"acm/main": primary})
        stacks["s2"] = {"components": {"terraform": {"acm/main": dr}}}
        return stacks

    def test_unprocessed_certificate_covered_by_dependency_passes(self):
        self.assert_result(self.dr_stacks())

    def test_unprocessed_certificate_without_the_san_fails(self):
        self.assert_result(
            self.dr_stacks(primary_sans=(DOMAIN,)),
            errors=["s2: acm/main: certificate api sets process_domain_validation_options: false, but no processed DNS certificate"],
        )

    def test_unprocessed_certificate_without_the_dependency_fails(self):
        self.assert_result(
            self.dr_stacks(depends=False),
            errors=["certificate api sets process_domain_validation_options: false"],
        )

    def test_unprocessed_certificate_depending_on_another_account_fails(self):
        self.assert_result(
            self.dr_stacks(dr_account="prod-eu"),
            errors=["depends on s1 acm/main, in account 'prod', not 'prod-eu'", "certificate api sets process_domain_validation_options: false"],
        )

    def test_unprocessed_certificate_without_an_account_fails(self):
        stacks = self.dr_stacks()
        del stacks["s2"]["components"]["terraform"]["acm/main"]["settings"]
        self.assert_result(
            stacks,
            errors=["s2: acm/main: has no settings.environment.account", "certificate api sets process_domain_validation_options: false"],
        )

    def test_unprocessed_certificate_depending_on_an_instance_without_an_account_fails(self):
        stacks = self.dr_stacks()
        del stacks["s1"]["components"]["terraform"]["acm/main"]["settings"]
        self.assert_result(
            stacks,
            errors=["depends on s1 acm/main, which has no settings.environment.account", "certificate api sets process_domain_validation_options: false"],
        )

    def test_both_instances_without_an_account_fail(self):
        # None == None must not pass as "the same account".
        stacks = self.dr_stacks()
        for name in ("s1", "s2"):
            del stacks[name]["components"]["terraform"]["acm/main"]["settings"]
        self.assert_result(
            stacks,
            errors=[
                "s2: acm/main: has no settings.environment.account",
                "depends on s1 acm/main, which has no settings.environment.account",
                "certificate api sets process_domain_validation_options: false",
            ],
        )

    def test_unprocessed_certificate_outside_the_zone_is_not_placed_but_still_checked(self):
        # One acm instance, a processed certificate in zone_id and an unprocessed one whose name is
        # outside it: zoned_names skips the unprocessed one (it writes no record), so no placement
        # error, while borrowed_validation_errors still requires a dependency that carries it.
        mixed = acm("!terraform.state network/main .zone_ids.main", (f"*.{DOMAIN}", [DOMAIN]))
        mixed["settings"] = {"environment": {"account": "prod"}}
        mixed["vars"]["dns_domains"]["other"] = {
            "domain_name": "api.other.example.org", "validation_method": "DNS", "process_domain_validation_options": False,
        }
        self.assert_result(
            stacks_with(**{"acm/main": mixed}),
            errors=["s1: acm/main: certificate other sets process_domain_validation_options: false"],
        )
        carrier = acm("", ("api.other.example.org", []))
        carrier["settings"] = {"environment": {"account": "prod"}}
        mixed["dependencies"] = {"components": [{"component": "acm/carrier"}]}
        self.assert_result(stacks_with(**{"acm/main": mixed, "acm/carrier": carrier}))

    def test_unprocessed_certificates_do_not_cover_each_other(self):
        stacks = self.dr_stacks()
        primary = stacks["s1"]["components"]["terraform"]["acm/main"]
        primary["vars"]["dns_domains"]["cert0"]["process_domain_validation_options"] = False
        primary["dependencies"] = {"components": [{"component": "acm/main", "stack": "s2"}]}
        self.assert_result(stacks, errors=["s1: acm/main: certificate cert0", "s1: acm/main: certificate cert0", "s1: acm/main: certificate cert0", "s2: acm/main: certificate api"])


SVC = "fnx-svc.example.net"
DEV = f"dev.{SVC}"
DELEGATED_ID = "!terraform.state dns-delegated .default_dns_zone_id"


def cp_stacks(**dev_extra):
    """E6b's target: an aws-dns-primary service domain, dev delegated from it (Cloud Posse
    aws-dns-delegated), the house dns writing into the delegated zone through external_zones."""
    main = instance("dns", {
        "external_zones": {"delegated": {"zone_id": DELEGATED_ID}},
        "records": {
            "services_delegation": {"zone_name": "delegated", "name": f"services.{DEV}", "type": "NS",
                                    "records": "!terraform.state network/services .zone_name_servers.services"},
            "www": {"zone_name": "delegated", "name": f"www.{DEV}", "type": "CNAME"},
        },
    })
    dev = {
        "dns-delegated": instance("aws-dns-delegated", {"zone_config": [{"subdomain": "dev", "zone_name": SVC}]}),
        "network/services": instance("dns", {"zones": {"services": {"name": f"services.{DEV}"}}}),
        "network/main": main,
        "acm/main": acm(DELEGATED_ID, (DEV, [f"*.{DEV}"])),
        **dev_extra,
    }
    return {
        "net": {"components": {"terraform": {"dns-primary": instance("aws-dns-primary", {"domain_names": [SVC]})}}},
        "dev": {"components": {"terraform": dev}},
    }


class VendoredDnsKindsTest(unittest.TestCase):
    assert_result = CheckDomainsTest.assert_result

    def test_target_layout_passes(self):
        self.assert_result(cp_stacks())

    def test_delegated_parent_held_nowhere_fails(self):
        stacks = cp_stacks()
        stacks["net"]["components"]["terraform"]["dns-primary"]["metadata"]["enabled"] = False
        self.assert_result(stacks, errors=[f"dev: dns-delegated zone dev ({DEV}) writes its NS record into zone_name {SVC}, which no deployable"])

    def test_delegated_below_a_closer_zone_of_its_stack_fails(self):
        stacks = cp_stacks()
        stacks["dev"]["components"]["terraform"]["dns-delegated"]["vars"]["zone_config"].append({"subdomain": "a.dev", "zone_name": SVC})
        self.assert_result(stacks, errors=[f"zone a.dev (a.{DEV}) writes its NS record into {SVC}, but its closest parent zone in the stack is {DEV}"])

    def test_delegated_without_root_delegation_below_a_stack_zone_fails(self):
        child = instance("aws-dns-delegated", {"zone_config": [{"subdomain": "x", "zone_name": DEV}], "create_root_delegation": False})
        self.assert_result(cp_stacks(**{"child": child}), errors=[f"child zone x (x.{DEV}) is below {DEV} (dns-delegated zone dev) but sets create_root_delegation: false"])

    def test_primary_below_a_stack_zone_fails(self):
        nested = instance("aws-dns-primary", {"domain_names": [f"p.{DEV}"]})
        self.assert_result(cp_stacks(**{"nested": nested}), errors=[f"an aws-dns-primary zone is a root, but sits below {DEV}"])

    def test_private_delegated_zone_is_not_public(self):
        private = instance("aws-dns-delegated", {"zone_config": [{"subdomain": "x", "zone_name": "nowhere.example"}], "dns_private_zone_enabled": True})
        self.assert_result(cp_stacks(**{"private": private}))

    def test_record_outside_its_external_zone_fails(self):
        stacks = cp_stacks()
        records = stacks["dev"]["components"]["terraform"]["network/main"]["vars"]["records"]
        records["www"]["name"] = "www.elsewhere.example.org"
        records["bad"] = {"zone_name": "nope", "name": f"x.{DEV}"}
        self.assert_result(stacks, errors=[
            "record bad: zone_name 'nope' is not a key of zones or external_zones",
            f"record www (zone delegated): www.elsewhere.example.org is not in its zone ({DEV})",
        ])

    def test_external_zone_by_name_and_literal_id(self):
        stacks = cp_stacks()
        main = stacks["dev"]["components"]["terraform"]["network/main"]["vars"]
        main["external_zones"] = {"delegated": {"name": DEV}, "lit": {"zone_id": "Z0123456789ABCDEFGHIJ"}}
        main["records"]["lit"] = {"zone_name": "lit", "name": "a.example.org"}
        self.assert_result(stacks, warnings=["record lit: external_zones.lit.zone_id is a literal zone id"])

    def test_subzone_not_delegated_through_the_external_zone_fails(self):
        stacks = cp_stacks()
        del stacks["dev"]["components"]["terraform"]["network/main"]["vars"]["records"]["services_delegation"]
        self.assert_result(stacks, errors=[f"zone services (services.{DEV}) is not delegated from its parent zone {DEV} (dns-delegated zone dev)"])

    def test_acm_reading_default_dns_zone_id(self):
        self.assert_result(cp_stacks(**{"acm/main": acm(DELEGATED_ID, ("api.other.example.org", []))}),
                           errors=[f"certificate cert0: api.other.example.org is not in its zone ({DEV})"])
        stacks = cp_stacks()
        stacks["dev"]["components"]["terraform"]["dns-delegated"]["vars"]["zone_config"] = []
        self.assert_result(stacks, errors=[
            "acm/main: zone_id reads dns-delegated .default_dns_zone_id, but dns-delegated has no zone_config entry",
            "network/main record services_delegation: external_zones.delegated.zone_id reads dns-delegated",
            "network/main record www: external_zones.delegated.zone_id reads dns-delegated",
        ])


    def test_duplicate_zone_names_fail(self):
        house = instance("dns", {"zones": {"dup": {"name": DEV}}})
        self.assert_result(cp_stacks(**{"old/main": house}), errors=[f"dev: public zone {DEV} is held twice: old/main zone dup, dns-delegated zone dev"])
        stacks = cp_stacks()
        stacks["staging"] = {"components": {"terraform": {"dns-delegated": stacks["dev"]["components"]["terraform"]["dns-delegated"]}}}
        self.assert_result(stacks, errors=[f"dev: aws-dns-delegated zone {DEV} is held by stacks dev, staging"])
        stacks["staging"]["components"]["terraform"]["dns-delegated"] = dict(
            stacks["dev"]["components"]["terraform"]["dns-delegated"], settings={"context": {"stage": "fixtures"}})
        self.assert_result(stacks)

    def test_bad_reads_and_names(self):
        stacks = cp_stacks(**{"acm/main": acm("!terraform.state dns-delegatd .default_dns_zone_id", (DEV, []))})
        self.assert_result(stacks, errors=["acm/main: zone_id `!terraform.state dns-delegatd .default_dns_zone_id` reads dns-delegatd in dev, which does not exist"])
        stacks = cp_stacks()
        stacks["dev"]["components"]["terraform"]["dns-delegated"]["vars"]["dns_private_zone_enabled"] = "true"
        errors, _ = check_domains.check(stacks)
        self.assertIn("acm/main: zone_id reads dns-delegated .default_dns_zone_id, a private zone", errors[0])
        stacks = cp_stacks()
        stacks["dev"]["components"]["terraform"]["network/main"]["vars"]["external_zones"]["delegated"] = {"name": "dev.fnx-svc.exmaple.net"}
        errors, _ = check_domains.check(stacks)
        self.assertIn("external_zones.delegated.name dev.fnx-svc.exmaple.net is no deployable public zone of any stack", errors[-1])

    def test_quoted_false_create_root_delegation_writes_no_ns(self):
        child = instance("aws-dns-delegated", {"zone_config": [{"subdomain": "x", "zone_name": DEV}], "create_root_delegation": "false"})
        self.assert_result(cp_stacks(child=child), errors=["but sets create_root_delegation: false"])

class LogPolicyQuotaTest(unittest.TestCase):
    """CloudWatch Logs: 10 account-scoped resource policies per region and account."""

    @staticmethod
    def logged(account, stage="dev", **variables):
        zones = {"main": {"name": f"{account}.example.org", "enable_query_logging": True}}
        found = instance("dns", {"zones": zones, **variables})
        found["settings"] = {"environment": {"account": account}, "context": {"stage": stage}}
        return found

    def stacks(self, count, account="dev", stage="dev", **extra):
        held = {f"q{i}": self.logged(account, stage) for i in range(count)}
        return {"s1": {"components": {"terraform": {**held, **extra}}}}

    def test_ten_policies_pass(self):
        self.assertEqual(check_domains.log_policy_errors(self.stacks(10)), [])

    def test_eleven_policies_in_one_account_fail(self):
        errors = check_domains.log_policy_errors(self.stacks(11))
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("account dev region us-east-1: 11 CloudWatch Logs resource policies", errors[0])

    def test_counted_across_stacks_by_account(self):
        stacks = self.stacks(6)
        stacks["s2"] = self.stacks(5)["s1"]
        self.assertEqual(len(check_domains.log_policy_errors(stacks)), 1)
        stacks["s2"] = self.stacks(5, account="staging")["s1"]
        self.assertEqual(check_domains.log_policy_errors(stacks), [])

    def test_waf_counts_in_its_region_and_cloudfront_in_us_east_1(self):
        def waf(scope, **variables):
            found = instance("waf", {"scope": scope, "region": "us-east-2", "enable_logging": True, **variables})
            found["settings"] = {"environment": {"account": "dev"}, "context": {"stage": "dev"}}
            return found
        self.assertEqual(len(check_domains.log_policy_errors(self.stacks(10, w=waf("CLOUDFRONT")))), 1)
        self.assertEqual(check_domains.log_policy_errors(self.stacks(10, w=waf("REGIONAL"))), [])
        quiet = waf("CLOUDFRONT", manage_log_resource_policy=False)
        self.assertEqual(check_domains.log_policy_errors(self.stacks(10, w=quiet)), [])
        off = waf("CLOUDFRONT", enabled=False)
        self.assertEqual(check_domains.log_policy_errors(self.stacks(10, w=off)), [])

    def test_waf_without_enable_logging_counts_by_its_default(self):
        found = instance("waf", {"scope": "CLOUDFRONT", "region": "us-east-2"})
        found["settings"] = {"environment": {"account": "dev"}, "context": {"stage": "dev"}}
        errors = check_domains.log_policy_errors(self.stacks(10, w=found))
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("account dev region us-east-1: 11 CloudWatch Logs resource policies", errors[0])

    @staticmethod
    def mapped(found, **account_map):
        found["settings"]["account_map"] = {"full_account_map": account_map}
        return found

    def test_dns_account_zones_count_in_the_role_accounts_name(self):
        role = "arn:aws:iam::222222222222:role/dns"
        remote = self.logged("dev", multi_account_dns_delegation=True, dns_account_assume_role_arn=role)
        accounts = {"222222222222": {"network"}}
        self.assertEqual(check_domains.log_policies("s1", "n", remote, accounts), ([("network", "us-east-1")], []))
        # Counted with the network account's own policies, from the account map.
        stacks = self.stacks(10, account="network")
        stacks["s2"] = {"components": {"terraform": {"d": self.mapped(remote, dev="111111111111", network="222222222222")}}}
        errors = check_domains.log_policy_errors(stacks)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("account network region us-east-1: 11", errors[0])

    def test_shared_placeholder_id_counts_in_each_account(self):
        role = "arn:aws:iam::123456789012:role/dns"
        remote = self.logged("dev", multi_account_dns_delegation=True, dns_account_assume_role_arn=role)
        accounts = {"123456789012": {"network", "root"}}
        self.assertEqual(
            check_domains.log_policies("s1", "n", remote, accounts),
            ([("network", "us-east-1"), ("root", "us-east-1")], []),
        )

    def test_unknown_role_account_id_fails(self):
        role = "arn:aws:iam::999999999999:role/dns"
        remote = self.logged("dev", multi_account_dns_delegation=True, dns_account_assume_role_arn=role)
        errors = check_domains.log_policy_errors({"s1": {"components": {"terraform": {"d": remote}}}})
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("names account id 999999999999, which no stack", errors[0])

    def test_dns_account_profile_counts_in_the_dns_stacks_account(self):
        """E4f5c: the profile chains into a role in settings.dns.stack, so its policy is in that stack's account."""
        remote = self.logged("dev", multi_account_dns_delegation=True, dns_account_profile_name="dns-primary")
        remote["settings"]["dns"] = {"stack": "net"}
        stacks = self.stacks(10, account="network")
        stacks["net"] = stacks.pop("s1")
        stacks["s2"] = {"components": {"terraform": {"d": remote}}}
        self.assertEqual(check_domains.log_policies("s2", "d", remote, {}, stacks), ([("network", "us-east-1")], []))
        errors = check_domains.log_policy_errors(stacks)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("account network region us-east-1: 11", errors[0])
        # No such settings.dns.stack: nothing to count against, so it fails closed.
        remote["settings"]["dns"] = {"stack": "missing"}
        errors = check_domains.log_policy_errors(stacks)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("s2: d: dns_account_profile_name is set but settings.dns.stack 'missing' has no single", errors[0])

    def test_dns_account_zones_without_a_role_count_in_the_own_account(self):
        moved = self.logged("dev", multi_account_dns_delegation=True)
        self.assertEqual(check_domains.log_policies("s1", "n", moved, {}), ([("dev", "us-east-1")], []))
        external = {"e": {"name": "x.example.org", "enable_query_logging": True, "dns_account": True}}
        both = self.logged("dev", external_zones=external)
        # Two policy resources (the local one and the aws.dns_account one), both in dev.
        self.assertEqual(
            check_domains.log_policies("s1", "n", both, {}), ([("dev", "us-east-1"), ("dev", "us-east-1")], [])
        )

    def test_unlogged_private_disabled_and_fixture_instances_do_not_count(self):
        private = {"p": {"name": "p.example.org", "enable_query_logging": True, "vpc_associations": ["v"]}}
        self.assertEqual(check_domains.log_policies("s1", "n", instance("dns", {"zones": private}), {}), ([], []))
        self.assertEqual(check_domains.log_policy_errors(self.stacks(11, stage="fixtures")), [])
        disabled = self.logged("dev")
        disabled["metadata"]["enabled"] = False
        self.assertEqual(check_domains.log_policy_errors(self.stacks(10, extra=disabled)), [])

    def test_check_reports_the_quota(self):
        errors, _ = check_domains.check(self.stacks(11))
        self.assertTrue(any("CloudWatch Logs resource policies" in e for e in errors), errors)

    def test_policy_names_collide_per_account(self):
        # Pinned to one name in two accounts (dev, staging): distinct policies.
        apart = {"s1": {"components": {"terraform": {"m": self.logged("dev", query_logging_name="ue1-main")}}},
                 "s2": {"components": {"terraform": {"m": self.logged("staging", query_logging_name="ue1-main")}}}}
        self.assertEqual(check_domains.log_policy_name_errors(apart), [])
        # The same name twice in one account, pinned or derived from the same first zone.
        clash = self.stacks(1, extra=self.logged("dev", query_logging_name="dev-example-org"))
        errors = check_domains.log_policy_name_errors(clash)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("account dev: route53-query-logging-dev-example-org", errors[0])
        unpinned = self.logged("dev")
        unpinned["vars"]["zones"]["main"]["enable_query_logging"] = False
        self.assertEqual(check_domains.log_policy_name_errors(self.stacks(1, extra=unpinned)), [])


NET_ID = "111111111111"
DEV_ID = "222222222222"
ROLE = f"arn:aws:iam::{NET_ID}:role/fnx-ue1-network-dns-apply-dev"
PROFILE = "dns-primary"


def write_document(*names: str, effect: str = "Allow", operator: str = "ForAllValues:StringEquals", types=("NS", "DS")) -> str:
    """A delegation role's NS/DS write statement, as catalog/aws-iam-role/dns-delegation writes it."""
    condition = {operator: {check_domains.RECORD_NAMES_KEY: list(names)}}
    if types is not None:
        condition[operator][check_domains.RECORD_TYPES_KEY] = list(types)
    return json.dumps({"Statement": [{"Sid": "WriteDelegation", "Effect": effect, "Action": check_domains.WRITE_ACTION,
                                      "Resource": "arn:aws:route53:::hostedzone/*", "Condition": condition}]})


def signed_stacks():
    """E6b-inst's target: network signs and logs the apex, dev its delegated zone, aws.primary's role allows it alone."""
    off = {"account_map_enabled": False}
    role = instance("aws-iam-role", {
        **off, "name": "dns-apply-dev",
        "context": {"tenant": "fnx", "environment": "ue1", "stage": "network", "label_order": ["tenant", "environment", "stage", "name"]},
        "principals": {"AWS": [f"arn:aws:iam::{DEV_ID}:root"]},
        "assume_role_conditions": [{"test": "ArnLike", "variable": "aws:PrincipalArn", "values": [
            f"arn:aws:iam::{DEV_ID}:role/fnx-*-ci-apply", f"arn:aws:iam::{DEV_ID}:role/OrganizationAccountAccessRole"]}],
        "policy_statements": {"ReadZones": {"effect": "Allow", "actions": ["route53:ListHostedZones"], "resources": ["*"]}},
        "policy_documents": [write_document(DEV)],
    })
    role["settings"] = {"environment": {"account_id": NET_ID, "domain_name": SVC}, "context": {"tenant": "fnx"},
                        "dns": {"delegated_stage": "dev"}, "account_map": {"full_account_map": {"network": NET_ID, "dev": DEV_ID}}}
    plan = copy.deepcopy(role)
    plan["vars"].update(name="dns-plan-dev", policy_documents=None, assume_role_conditions=[
        {"test": "ArnLike", "variable": "aws:PrincipalArn", "values": [f"arn:aws:iam::{DEV_ID}:role/fnx-*-ci-plan"]}])
    signer = lambda key, name: instance("dns", {"dnssec_enabled": True, "external_zones": {
        key: {"name": name, "dnssec_enabled": True, "enable_query_logging": True}}})
    delegated = instance("aws-dns-delegated", {**off, "zone_config": [{"subdomain": "dev", "zone_name": SVC}],
                                               "dns_primary_profile_name": PROFILE})
    delegated["settings"] = {"environment": {"account_id": DEV_ID}, "context": {"stage": "dev"},
                             "dns": {"stack": "net", "profile": PROFILE}}
    delegated["auth"] = {"identities": {PROFILE: {"required": True}}}
    return {
        "net": {"components": {"terraform": {
            "aws-dns-primary": instance("aws-dns-primary", {**off, "domain_names": [SVC]}),
            "aws-iam-role/dns-apply-dev": role,
            "aws-iam-role/dns-plan-dev": plan,
            "network/primary": signer("apex", SVC),
        }}},
        "dev": {"components": {"terraform": {"aws-dns-delegated": delegated, "network/main": signer("main", DEV)}}},
    }


class VendoredSigningTest(unittest.TestCase):
    """The #449 allowlist reason (CKV2_AWS_38/39: the house dns signs and logs them), enforced."""

    def errors(self, stacks):
        return check_domains.vendored_dns_errors(stacks)

    def test_target_passes_and_disabled_instances_are_skipped(self):
        self.assertEqual(self.errors(signed_stacks()), [])
        stacks = signed_stacks()
        del stacks["dev"]["components"]["terraform"]["network/main"]
        stacks["dev"]["components"]["terraform"]["aws-dns-delegated"]["metadata"]["enabled"] = False
        self.assertEqual(self.errors(stacks), [])

    def test_unlisted_unsigned_or_unlogged_zone_fails(self):
        stacks = signed_stacks()
        del stacks["net"]["components"]["terraform"]["network/primary"]
        errors = self.errors(stacks)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(f"net: aws-dns-primary: aws-dns-primary zone {SVC} is not an external_zones entry", errors[0])
        for where, key in (("entry", "enable_query_logging"), ("entry", "dnssec_enabled"), ("instance", "dnssec_enabled")):
            with self.subTest(f"{where} {key}"):
                stacks = signed_stacks()
                main = stacks["dev"]["components"]["terraform"]["network/main"]["vars"]
                (main["external_zones"]["main"] if where == "entry" else main)[key] = False
                errors = self.errors(stacks)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn("network/main external_zones.main must set dnssec_enabled and enable_query_logging", errors[0])

    def test_listing_by_zone_id_reading_the_delegated_zone_passes(self):
        stacks = signed_stacks()
        entry = stacks["dev"]["components"]["terraform"]["network/main"]["vars"]["external_zones"]["main"]
        entry.pop("name")
        entry["zone_id"] = "!terraform.state aws-dns-delegated .default_dns_zone_id"
        self.assertEqual(self.errors(stacks), [])

    def test_account_map_lookup_fails(self):
        stacks = signed_stacks()
        del stacks["net"]["components"]["terraform"]["aws-iam-role/dns-apply-dev"]["vars"]["account_map_enabled"]
        errors = self.errors(stacks)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("aws-iam-role/dns-apply-dev: account_map_enabled must be false", errors[0])

    def test_record_names_from_statements_and_documents(self):
        statement = {"effect": "Allow", "actions": [check_domains.WRITE_ACTION],
                     "condition": {"StringEquals": {check_domains.RECORD_NAMES_KEY: f"qa.{SVC}."}}}
        role = instance("aws-iam-role", {"policy_statements": {"W": statement}, "policy_documents": [
            "not json", json.dumps({"Statement": {"Effect": "Allow", "Action": "route53:Change*", "Condition": {
                "ForAllValues:StringEquals": {check_domains.RECORD_NAMES_KEY: [DEV]}}}})]})
        self.assertEqual(check_domains.record_names(role), {f"qa.{SVC}", DEV})

    def test_record_names_count_only_allowed_ns_writes(self):
        """A Deny, another action or a non-NS type naming a zone allows nothing; a widening operator is no restriction."""
        prod = f"prod.{SVC}"
        widening = write_document(prod, operator="StringNotEquals", types=None)
        self.assertEqual(check_domains.record_names(instance("aws-iam-role", {"policy_documents": [widening]})),
                         {check_domains.ANY_NAME})
        not_granting = {
            "deny": write_document(prod, effect="Deny"),
            "other action": json.dumps({"Statement": [{"Effect": "Allow", "Action": "route53:GetHostedZone", "Condition": {
                "StringEquals": {check_domains.RECORD_NAMES_KEY: [prod]}}}]}),
            "not ns": write_document(prod, types=("TXT",)),
        }
        for case, document in not_granting.items():
            with self.subTest(case):
                self.assertEqual(check_domains.record_names(instance("aws-iam-role", {"policy_documents": [document]})), set())
        unconditioned = json.dumps({"Statement": [{"Effect": "Allow", "Action": "route53:*", "Resource": "*"}]})
        self.assertEqual(check_domains.record_names(instance("aws-iam-role", {"policy_documents": [unconditioned]})),
                         {check_domains.ANY_NAME})

    def test_deny_naming_the_zone_does_not_allow_it(self):
        stacks = signed_stacks()
        stacks["net"]["components"]["terraform"]["aws-iam-role/dns-apply-dev"]["vars"]["policy_documents"] = [
            write_document(DEV, effect="Deny")]
        errors = self.errors(stacks)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(f"zone {DEV}: the delegation role {ROLE} does not allow it", errors[0])

    def test_role_allowing_another_stage_or_every_name_fails(self):
        """#471's HIGH: one role for every stage lets a dev principal rewrite prod's delegation."""
        prod = f"prod.{SVC}"
        unconditioned = json.dumps({"Statement": [{"Effect": "Allow", "Action": check_domains.WRITE_ACTION, "Resource": "*"}]})
        for case, document, named in (("shared", write_document(DEV, f"staging.{SVC}", prod), f"of names ['{DEV}', '{prod}', 'staging.{SVC}']"),
                                      ("unconditioned", unconditioned, "of names ['*']")):
            with self.subTest(case):
                stacks = signed_stacks()
                stacks["net"]["components"]["terraform"]["aws-iam-role/dns-apply-dev"]["vars"]["policy_documents"] = [document]
                errors = self.errors(stacks)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(f"the apply role {ROLE} allows {check_domains.WRITE_ACTION} {named}", errors[0])

    def test_role_trusting_another_account_fails(self):
        stacks = signed_stacks()
        role = stacks["net"]["components"]["terraform"]["aws-iam-role/dns-apply-dev"]["vars"]
        role["principals"]["AWS"].append("arn:aws:iam::333333333333:root")
        errors = self.errors(stacks)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(f"trusts AWS arn:aws:iam::333333333333:root, outside account {DEV_ID}", errors[0])
        role["principals"] = {"AWS": ["*"]}
        self.assertIn("trusts AWS *", self.errors(stacks)[0])
        stacks = signed_stacks()
        stacks["dev"]["components"]["terraform"]["aws-dns-delegated"]["settings"]["environment"]["account_id"] = "444444444444"
        self.assertEqual(self.errors(stacks), [f"dev: aws-dns-delegated: the delegation role {ROLE} is not this stage account's "
                                               "(444444444444): its settings.dns.delegated_stage is 'dev'"])

    def no_consumer(self):
        stacks = signed_stacks()
        stacks["dev"]["components"]["terraform"]["aws-dns-delegated"]["metadata"]["enabled"] = False
        return stacks, stacks["net"]["components"]["terraform"]

    def test_dns_roles_are_checked_without_a_consumer(self):
        """#572 review: the E6b flip enables the roles before the consumers, and ci-plan may assume any *-dns-plan-<stage>."""
        stacks, net = self.no_consumer()
        self.assertEqual(self.errors(stacks), [])
        net["aws-iam-role/dns-plan-dev"]["vars"]["policy_documents"] = [write_document(DEV)]
        errors = self.errors(stacks)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("net: aws-iam-role/dns-plan-dev: the plan role", errors[0])
        self.assertIn("allows route53:ChangeResourceRecordSets", errors[0])
        stacks, net = self.no_consumer()
        net["aws-iam-role/rogue"] = rogue = copy.deepcopy(net["aws-iam-role/dns-apply-dev"])
        rogue["vars"]["name"] = "x-dns-plan-dev"
        errors = self.errors(stacks)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("net: aws-iam-role/rogue: a DNS role must be the instance aws-iam-role/dns-<plan|apply>-<stage>", errors[0])

    def test_aws_primary_signs_in_as_the_required_dns_profile(self):
        """E4f5a: no template; aws.primary's profile is settings.dns.profile, required, so CI's chain reaches it."""
        delegated = lambda stacks: stacks["dev"]["components"]["terraform"]["aws-dns-delegated"]
        cases = {
            "other profile": (lambda d: d["vars"].update(dns_primary_profile_name="core-dns/terraform"),
                              "dns_primary_profile_name 'core-dns/terraform' is not settings.dns.profile 'dns-primary'"),
            "unset (the mixin default)": (lambda d: d["vars"].pop("dns_primary_profile_name"),
                                          "dns_primary_profile_name None is not settings.dns.profile 'dns-primary'"),
            "not required": (lambda d: d["auth"]["identities"][PROFILE].update(required=False),
                             "auth.identities.dns-primary.required is not true"),
            "required as the string false": (lambda d: d["auth"]["identities"][PROFILE].update(required="false"),
                                             "auth.identities.dns-primary.required is not true"),
            "required on another key": (lambda d: d.update(auth={"identities": {"ci": {"required": True}}}),
                                        "auth.identities.dns-primary.required is not true"),
            "no auth": (lambda d: d.pop("auth"), "auth.identities.dns-primary.required is not true"),
            "profile renamed, key left": (lambda d: d["settings"]["dns"].update(profile="dns-x"),
                                          "dns_primary_profile_name 'dns-primary' is not settings.dns.profile 'dns-x'"),
            "no settings.dns.profile": (lambda d: d["settings"]["dns"].pop("profile"), "settings.dns.profile is None"),
            "empty settings.dns.profile": (lambda d: d["settings"]["dns"].update(profile=""), "settings.dns.profile is ''"),
        }
        for case, (mutate, named) in cases.items():
            with self.subTest(case):
                stacks = signed_stacks()
                mutate(delegated(stacks))
                errors = self.errors(stacks)
                self.assertTrue(errors and all(e.startswith("dev: aws-dns-delegated: ") for e in errors), errors)
                self.assertTrue(any(named in e for e in errors), errors)
        # The string "true" reads as true, as ci_apply_role_arn.flag reads every other boolean.
        stacks = signed_stacks()
        delegated(stacks)["auth"]["identities"][PROFILE]["required"] = "true"
        self.assertEqual(self.errors(stacks), [])
        # A leftover template is inert (the mixin reads no account_map role): the profile still decides.
        stacks = signed_stacks()
        delegated(stacks)["vars"]["account_map"] = {"iam_role_arn_templates": {"dns-delegation": ROLE.replace("dev", "prod")}}
        self.assertEqual(self.errors(stacks), [])

    def test_a_profile_var_is_settings_dns_profile_even_when_disabled(self):
        stacks = signed_stacks()
        delegated = stacks["dev"]["components"]["terraform"]["aws-dns-delegated"]
        delegated["metadata"]["enabled"] = False
        del stacks["dev"]["components"]["terraform"]["network/main"]
        delegated["auth"] = {}
        self.assertEqual(self.errors(stacks), [])  # disabled: required is not demanded yet
        delegated["vars"]["dns_primary_profile_name"] = "core-dns/terraform"
        self.assertEqual(self.errors(stacks), [
            "dev: aws-dns-delegated: dns_primary_profile_name 'core-dns/terraform' is not settings.dns.profile 'dns-primary': "
            "the second provider must sign in as the DNS identity CI chains into the derived dns_arn"])
        stacks = signed_stacks()
        main = stacks["dev"]["components"]["terraform"]["network/main"]
        main["settings"] = copy.deepcopy(stacks["dev"]["components"]["terraform"]["aws-dns-delegated"]["settings"])
        main["vars"]["dns_account_profile_name"] = "other"
        errors = self.errors(stacks)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("dev: network/main: dns_account_profile_name 'other' is not settings.dns.profile", errors[0])
        main["vars"]["dns_account_profile_name"] = PROFILE
        self.assertEqual(self.errors(stacks), [])
        # An abstract only carries defaults: its instances are checked.
        abstract = copy.deepcopy(main)
        abstract["metadata"]["type"], abstract["vars"]["dns_account_profile_name"] = "abstract", "other"
        stacks["dev"]["components"]["terraform"]["dns-defaults"] = abstract
        self.assertEqual(self.errors(stacks), [])

    def test_apply_role_allows_only_reads_and_its_ns_ds_write(self):
        statement = lambda **s: json.dumps({"Statement": [{"Effect": "Allow", "Resource": "*", **s}]})
        cases = {
            "other types, no names": (statement(Action=check_domains.WRITE_ACTION, Condition={"ForAllValues:StringEquals": {
                check_domains.RECORD_TYPES_KEY: ["A", "CNAME"]}}), "of names ['*']; route53:ChangeResourceRecordSets of types ['A', 'CNAME']"),
            "other actions": (statement(Action=["route53:DeleteHostedZone", "sts:AssumeRole"]), "allows route53:DeleteHostedZone; sts:AssumeRole"),
            "no types": (write_document(DEV, types=None), "of types ['*']"),
            "not action": (statement(NotAction="iam:*"), "allows NotAction"),
        }
        for case, (document, named) in cases.items():
            with self.subTest(case):
                stacks, net = self.no_consumer()
                net["aws-iam-role/dns-apply-dev"]["vars"]["policy_documents"].append(document)
                errors = self.errors(stacks)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(f"the apply role {ROLE} ", errors[0])
                self.assertIn(named, errors[0])

    def test_policy_documents_are_read_as_terraform_reads_them(self):
        """#572 round 3: aws_iam_policy_document decodes keys case-insensitively, the last duplicate winning."""
        cases = {
            "lowercase keys": ('{"statement":[{"effect":"Allow","action":"route53:ChangeResourceRecordSets","resource":"*"}]}',
                               "that are not IAM elements"),
            "lowercase route53:*": ('{"statement":[{"effect":"Allow","action":"route53:*","resource":"*"}]}',
                                    "that are not IAM elements"),
            "case-only duplicate": ('{"Statement":[{"Effect":"Deny","effect":"Allow","Action":"route53:*","Resource":"*"}]}',
                                    "duplicate keys (case-insensitive)"),
            "not json": ("not json", "is not valid JSON"),
            "no statement": ('{"Version": "2012-10-17"}', "has no Statement"),
        }
        for kind in ("plan", "apply"):
            for case, (document, named) in cases.items():
                with self.subTest(f"{kind}: {case}"):
                    stacks, net = self.no_consumer()
                    net[f"aws-iam-role/dns-{kind}-dev"]["vars"]["policy_documents"] = [document]
                    errors = self.errors(stacks)
                    self.assertEqual(len(errors), 1, errors)
                    self.assertIn(f"net: aws-iam-role/dns-{kind}-dev: the {kind} role ", errors[0])
                    self.assertIn("policy_documents[0] ", errors[0])
                    self.assertIn(named, errors[0])
        condition = {"ForAllValues:StringEquals": {check_domains.RECORD_NAMES_KEY: [DEV], check_domains.RECORD_TYPES_KEY: ["NS"]}}
        self.assertEqual(check_domains.document_statements(json.dumps({"Statement": {"Effect": "Allow", "Condition": condition}}))[1],
                         None)

    def test_role_name_suffix_is_its_kind_and_stage(self):
        for key, name in (("dns-apply-dev", "dns-apply-dev-dns-plan-dev"), ("dns-plan-dev", "dns-plan-prod")):
            with self.subTest(name):
                stacks, net = self.no_consumer()
                net[f"aws-iam-role/{key}"]["vars"]["name"] = name
                errors = self.errors(stacks)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(f"its role name 'fnx-ue1-network-{name}' must end with {key}", errors[0])

    def test_any_case_dns_role_name_counts(self):
        stacks, net = self.no_consumer()
        net["aws-iam-role/rogue"] = rogue = copy.deepcopy(net["aws-iam-role/dns-plan-dev"])
        rogue["vars"].update(name="x-DNS-PLAN-dev", label_value_case="none")
        errors = self.errors(stacks)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("net: aws-iam-role/rogue: a DNS role must be the instance", errors[0])

    def test_dns_role_stage_must_be_a_delegated_workload_stage(self):
        """Unset, a core account, unknown, or a workload account with no aws-dns-delegated (prod-eu: B5)."""
        for stage in (None, "network", "qa", "prod-eu"):
            with self.subTest(stage):
                stacks, net = self.no_consumer()
                net["aws-iam-role/dns-plan-dev"]["settings"]["account_map"]["full_account_map"]["prod-eu"] = "555555555555"
                net["aws-iam-role/dns-plan-dev"]["settings"]["dns"]["delegated_stage"] = stage
                net["aws-iam-role/dns-plan-dev"]["metadata"]["enabled"] = False  # disabled instances too
                errors = self.errors(stacks)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(f"settings.dns.delegated_stage {stage!r} is not the stage of an aws-dns-delegated instance", errors[0])

    def test_plan_role_trust_stays_keyed_to_the_stage_account(self):
        org = {"test": "StringEquals", "variable": "aws:PrincipalOrgID", "values": ["o-abc"]}
        cases = {
            "org-wide": lambda v: v.update(principals={"AWS": ["*"]}, assume_role_conditions=v["assume_role_conditions"] + [org]),
            "two accounts": lambda v: v["principals"]["AWS"].append(f"arn:aws:iam::{NET_ID}:root"),
            "the network account": lambda v: v.update(principals={"AWS": [f"arn:aws:iam::{NET_ID}:root"]}),
        }
        for case, change in cases.items():
            with self.subTest(case):
                stacks, net = self.no_consumer()
                change(net["aws-iam-role/dns-plan-dev"]["vars"])
                errors = self.errors(stacks)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(f"outside account {DEV_ID}", errors[0])

    def test_trust_is_pinned_to_the_tenant(self):
        for key, value in (("dns-plan-dev", f"arn:aws:iam::{DEV_ID}:role/*-ci-plan"),
                           ("dns-apply-dev", f"arn:aws:iam::{DEV_ID}:role/other-ue1-dev-ci-apply")):
            with self.subTest(key):
                stacks, net = self.no_consumer()
                net[f"aws-iam-role/{key}"]["vars"]["assume_role_conditions"][0]["values"][0] = value
                errors = self.errors(stacks)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(f"lets aws:PrincipalArn {value} assume it: only {DEV_ID}'s <tenant>-*-ci-", errors[0])

    def test_private_zone_in_the_dns_stack_fails(self):
        stacks = signed_stacks()
        stacks["net"]["components"]["terraform"]["network/primary"]["vars"]["zones"] = {
            "internal": {"name": f"internal.{SVC}", "vpc_associations": ["vpc-1"]}}
        errors = self.errors(stacks)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(f"net: network/primary: zone internal.{SVC} is private, in settings.dns.stack", errors[0])
        stacks["net"]["components"]["terraform"]["network/primary"]["vars"]["zones"]["internal"]["vpc_associations"] = []
        self.assertEqual(self.errors(stacks), [])

    def test_role_widening_inputs_fail(self):
        """#471 round 4: aws-iam-role inputs beyond principals and the policies must not widen the role."""
        cases = {
            "managed_policy_arns": (["arn:aws:iam::aws:policy/AmazonRoute53FullAccess"], "attaches managed policies"),
            "github_oidc_provider_enabled": (True, "trusts GitHub OIDC"),
            "eks_oidc_provider_enabled": ("true", "trusts an EKS OIDC provider"),
            "assume_role_policy": (json.dumps({"Statement": [{"Effect": "Allow", "Principal": {
                "AWS": "arn:aws:iam::999999999999:root"}, "Action": "sts:AssumeRole"}]}), "sets a raw assume_role_policy"),
            "policy_name": ("dns-writer", "sets policy_name"),
        }
        for key, (value, named) in cases.items():
            with self.subTest(key):
                stacks = signed_stacks()
                stacks["net"]["components"]["terraform"]["aws-iam-role/dns-apply-dev"]["vars"][key] = value
                errors = self.errors(stacks)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(f"the apply role {ROLE} {named}", errors[0])
        stacks = signed_stacks()
        role = stacks["net"]["components"]["terraform"]["aws-iam-role/dns-apply-dev"]["vars"]
        role.update(managed_policy_arns=[], github_oidc_provider_enabled=False, assume_role_policy=None,
                    policy_name="")
        self.assertEqual(self.errors(stacks), [])

    def test_role_trusting_ci_plan_or_any_principal_fails(self):
        """Owner rule 2026-10-31: the per-stage write roles never trust the CI plan roles."""
        arn = f"arn:aws:iam::{DEV_ID}:role/"
        unlimited = "has no assume_role_conditions"
        cases = {
            "no conditions": ([], unlimited),
            "another variable": ([{"test": "StringEquals", "variable": "aws:PrincipalTag/x", "values": ["y"]}], unlimited),
            "widening operator": ([{"test": "ArnNotLike", "variable": "aws:PrincipalArn", "values": [f"{arn}x"]}], unlimited),
            "ci-plan": ([{"test": "ArnLike", "variable": "aws:PrincipalArn", "values": [f"{arn}fnx-*-ci-plan"]}],
                        f"lets aws:PrincipalArn {arn}fnx-*-ci-plan assume it"),
            "bare *": ([{"test": "StringLike", "variable": "aws:PrincipalArn", "values": ["*"]}], "lets aws:PrincipalArn * assume"),
            "no values": ([{"test": "ArnLike", "variable": "aws:PrincipalArn", "values": []}], "lets aws:PrincipalArn None"),
            "other account": ([{"test": "ArnEquals", "variable": "aws:PrincipalArn",
                                "values": ["arn:aws:iam::333333333333:role/fnx-ue1-dev-ci-apply"]}], "333333333333"),
            "plan beside apply": ([{"test": "ArnLike", "variable": "aws:PrincipalArn",
                                    "values": [f"{arn}fnx-*-ci-apply", f"{arn}fnx-ue1-dev-ci-plan"]}], "ci-plan"),
        }
        for case, (conditions, named) in cases.items():
            with self.subTest(case):
                stacks = signed_stacks()
                stacks["net"]["components"]["terraform"]["aws-iam-role/dns-apply-dev"]["vars"]["assume_role_conditions"] = conditions
                errors = self.errors(stacks)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(f"the apply role {ROLE} ", errors[0])
                self.assertIn(named, errors[0])
        stacks = signed_stacks()
        stacks["net"]["components"]["terraform"]["aws-iam-role/dns-apply-dev"]["vars"]["assume_role_conditions"].append(
            {"test": "ArnNotLike", "variable": "aws:PrincipalArn", "values": [f"{arn}fnx-*-ci-plan"]})
        self.assertEqual(self.errors(stacks), [])

    def plan_errors(self, change):
        stacks = signed_stacks()
        change(stacks["net"]["components"]["terraform"]["aws-iam-role/dns-plan-dev"]["vars"])
        return self.errors(stacks)

    def test_plan_role_writing_or_trusting_more_than_ci_plan_fails(self):
        """E4f OQ-F2: the stage's plan role reads Route 53 only and trusts only that stage's *-ci-plan."""
        arn, plan_role = f"arn:aws:iam::{DEV_ID}:role/", ROLE.replace("dns-apply-dev", "dns-plan-dev")
        trust = lambda *values: lambda v: v.update(assume_role_conditions=[
            {"test": "ArnLike", "variable": "aws:PrincipalArn", "values": list(values)}])
        statement = lambda **s: lambda v: v["policy_statements"].update(X={"effect": "Allow", "resources": ["*"], **s})
        cases = {
            "write document": (lambda v: v.update(policy_documents=[write_document(DEV)]), "allows route53:ChangeResourceRecordSets"),
            "route53:*": (statement(actions=["route53:*"]), "allows route53:*"),
            "other service": (statement(actions=["sts:AssumeRole"]), "allows sts:AssumeRole"),
            "not_actions": (statement(not_actions=["route53:ChangeResourceRecordSets"]), "allows NotAction"),
            "OrganizationAccountAccessRole": (trust(f"{arn}fnx-*-ci-plan", f"{arn}OrganizationAccountAccessRole"),
                                              "OrganizationAccountAccessRole assume it"),
            "ci-apply": (trust(f"{arn}fnx-*-ci-apply"), f"lets aws:PrincipalArn {arn}fnx-*-ci-apply assume it"),
            "* in condition": (trust(f"{arn}*"), f"lets aws:PrincipalArn {arn}* assume it"),
            "* principal": (lambda v: v.update(principals={"AWS": ["*"]}), "trusts AWS *"),
            "no condition": (lambda v: v.update(assume_role_conditions=[]), "the CI apply roles included"),
            "managed policy": (lambda v: v.update(managed_policy_arns=["arn:aws:iam::aws:policy/ReadOnlyAccess"]),
                               "attaches managed policies"),
            "policy_name": (lambda v: v.update(policy_name="dns-reader"), "sets policy_name"),
        }
        for case, (change, named) in cases.items():
            with self.subTest(case):
                errors = self.plan_errors(change)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(f"net: aws-iam-role/dns-plan-dev: the plan role {plan_role} ", errors[0])
                self.assertIn(named, errors[0])
        deny = json.dumps({"Statement": [{"Effect": "Deny", "Action": "route53:*", "Resource": "*"}]})
        self.assertEqual(self.plan_errors(lambda v: v.update(policy_documents=[deny])), [])

    def test_missing_or_disabled_plan_role_fails(self):
        for case in ("missing", "disabled", "other stage", "no dns stack"):
            with self.subTest(case):
                stacks = signed_stacks()
                net, delegated = stacks["net"]["components"]["terraform"], stacks["dev"]["components"]["terraform"]["aws-dns-delegated"]
                if case == "missing":
                    del net["aws-iam-role/dns-plan-dev"]
                elif case == "disabled":
                    net["aws-iam-role/dns-plan-dev"]["metadata"]["enabled"] = False
                elif case == "other stage":
                    # A disabled dev consumer keeps dev a delegated stage, so the dev roles stay valid.
                    stacks["dev2"] = {"components": {"terraform": {"aws-dns-delegated": copy.deepcopy(delegated)}}}
                    stacks["dev2"]["components"]["terraform"]["aws-dns-delegated"]["metadata"]["enabled"] = False
                    delegated["settings"]["context"]["stage"] = "staging"
                else:
                    del delegated["settings"]["dns"]["stack"]
                errors = self.errors(stacks)
                # The derive's own reason (ci-apply-role-arn.py dns_role_arn), then what it costs.
                self.assertIn("is missing or disabled: this stage's CI plans could not read the apex zone", errors[0])
                if case in ("missing", "disabled"):
                    self.assertEqual(len(errors), 1, errors)
                    continue
                # Another stage or no settings.dns.stack also loses aws.primary's apply role.
                self.assertEqual(len(errors), 2, errors)
                self.assertIn(f"aws-iam-role/dns-apply-{'staging' if case == 'other stage' else 'dev'} in settings.dns.stack", errors[1])
                self.assertIn("has no apply role to sign in to", errors[1])

    def test_derived_arns_are_the_only_source(self):
        """E4f3/E4f5a: aws.primary's roles are the derive's dns_arn (ci-apply-role-arn.py), one name rule, no template."""
        stacks = signed_stacks()
        delegated = stacks["dev"]["components"]["terraform"]["aws-dns-delegated"]
        for kind in check_domains.ci_apply_role_arn.KINDS:
            _, role, derived, problem = check_domains.stage_role(stacks, delegated, kind)
            self.assertEqual((derived, problem), (ROLE.replace("apply", kind), None))
            self.assertEqual(derived, check_domains.ci_apply_role_arn.dns_role_arn(role))

    def test_enabled_consumer_with_a_disabled_apply_role_fails(self):
        stacks = signed_stacks()
        stacks["net"]["components"]["terraform"]["aws-iam-role/dns-apply-dev"]["metadata"]["enabled"] = "false"
        self.assertEqual(self.errors(stacks), [
            "dev: aws-dns-delegated: aws-iam-role/dns-apply-dev in settings.dns.stack 'net' is missing or disabled: "
            "aws.primary (aws-dns-delegated's dns_primary_profile_name) has no apply role to sign in to"])

    def house_consumer(self, **variables):
        """signed_stacks with dev's network/main a DNS consumer through variables (its aws.dns_account input)."""
        stacks = signed_stacks()
        main = stacks["dev"]["components"]["terraform"]["network/main"]
        main["settings"] = copy.deepcopy(stacks["dev"]["components"]["terraform"]["aws-dns-delegated"]["settings"])
        main["vars"].update(variables)
        return stacks, main

    def test_house_dns_consumer_needs_both_roles(self):
        """A house dns whose aws.dns_account uses a profile (E4f5b) is a consumer: both kinds derive."""
        for case, variables in (("profile", {"dns_account_profile_name": "dns-primary"}),):
            with self.subTest(case):
                stacks, main = self.house_consumer(**variables)
                self.assertEqual(self.errors(stacks), [])
                stacks["net"]["components"]["terraform"]["aws-iam-role/dns-plan-dev"]["metadata"]["enabled"] = False
                errors = [e for e in self.errors(stacks) if "network/main" in e]
                self.assertEqual(errors, ["dev: network/main: aws-iam-role/dns-plan-dev in settings.dns.stack 'net' is missing "
                                          "or disabled: the CI derive has no plan dns_arn for it"])
                main["metadata"]["enabled"] = False
                self.assertEqual([e for e in self.errors(stacks) if "network/main" in e], [])

    def test_enabled_house_dns_must_not_assume_a_role(self):
        """E4f5c: ci-plan cannot plan the ARN path (the apply role trusts only *-ci-apply), even the derived ARN."""
        for arn in (ROLE, ROLE.replace("apply", "plan"), ROLE.replace("dev", "prod")):
            with self.subTest(arn):
                stacks, main = self.house_consumer(dns_account_assume_role_arn=arn)
                self.assertEqual(self.errors(stacks), [
                    "dev: network/main: dns_account_assume_role_arn is set on an enabled dns: CI plans would assume the "
                    "apply role, which trusts only *-ci-apply; set dns_account_profile_name to settings.dns.profile and "
                    "auth.identities.<settings.dns.profile>.required instead"])
                main["metadata"]["enabled"] = "false"  # a disabled instance may keep it
                self.assertEqual([e for e in self.errors(stacks) if "network/main" in e], [])

    def test_a_required_dns_identity_makes_a_consumer(self):
        """D3: any component carrying auth.identities.<settings.dns.profile, else dns-primary>.required."""
        stacks, main = self.house_consumer()
        net = stacks["net"]["components"]["terraform"]
        for profile in (None, "dns-net"):
            with self.subTest(profile=profile):
                main["settings"]["dns"]["profile"] = profile
                main["auth"] = {"identities": {profile or "dns-primary": {"required": True}}}
                self.assertEqual(self.errors(stacks), [])
                net["aws-iam-role/dns-apply-dev"]["metadata"]["enabled"] = False
                self.assertIn("dev: network/main: aws-iam-role/dns-apply-dev in settings.dns.stack 'net' is missing or "
                              "disabled: the CI derive has no apply dns_arn for it", self.errors(stacks))
                net["aws-iam-role/dns-apply-dev"]["metadata"]["enabled"] = True
        # Another identity, or required false, is no DNS consumer.
        main["auth"] = {"identities": {"dns-primary": {"required": False}, "dns-net": {"required": True}}}
        main["settings"]["dns"]["profile"] = None
        net["aws-iam-role/dns-plan-dev"]["metadata"]["enabled"] = False
        self.assertEqual([e for e in self.errors(stacks) if "network/main" in e], [])

    def test_zone_ids_readers_follow_an_external_zone(self):
        # dns zone_ids maps external_zones keys too: acm keeps reading network/main .zone_ids.main.
        reader = "!terraform.state network/main .zone_ids.main"
        stacks = signed_stacks()
        stacks["dev"]["components"]["terraform"]["acm/main"] = acm(reader, (DEV, [f"*.{DEV}"]))
        self.assertEqual(check_domains.check(stacks)[0], [])
        entry = stacks["dev"]["components"]["terraform"]["network/main"]["vars"]["external_zones"]["main"]
        entry.pop("name")
        entry["zone_id"] = "!terraform.state aws-dns-delegated .default_dns_zone_id"
        self.assertEqual(check_domains.check(stacks)[0], [])
        stacks["dev"]["components"]["terraform"]["acm/main"] = acm(reader, ("api.other.example.org", []))
        errors, _ = check_domains.check(stacks)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(f"api.other.example.org is not in its zone ({DEV})", errors[0])

    def test_main_runs_it(self):
        stacks = signed_stacks()
        stacks["net"]["components"]["terraform"]["network/primary"]["vars"]["dnssec_enabled"] = False
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(stacks))), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(check_domains.main(), 1)
        self.assertIn("external_zones.apex must set dnssec_enabled", out.getvalue())

    def test_unallowed_name_fails(self):
        stacks = signed_stacks()
        stacks["dev"]["components"]["terraform"]["aws-dns-delegated"]["vars"]["zone_config"][0]["subdomain"] = "qa"
        stacks["dev"]["components"]["terraform"]["network/main"]["vars"]["external_zones"]["main"]["name"] = f"qa.{SVC}"
        errors = self.errors(stacks)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(f"zone qa.{SVC}: the delegation role {ROLE} does not allow it", errors[0])


class RoleArnTest(unittest.TestCase):
    """role_arn is ci-apply-role-arn.py's null-label name rule: each case is a bad input the old copy got wrong."""

    def arn(self, variables=None, context=None, **vars_):
        role = instance("aws-iam-role", {
            "name": "dns-apply-dev", **vars_, **(variables or {}),
            "context": {"tenant": "fnx", "environment": "ue1", "stage": "network",
                        "label_order": ["tenant", "environment", "stage", "name", "attributes"], **(context or {})}})
        role["settings"] = {"environment": {"account_id": NET_ID}}
        return check_domains.role_arn(role)

    def test_matches_the_delegation_role_template(self):
        self.assertEqual(self.arn(), ROLE)

    def test_var_over_context_special_characters_case_and_delimiter(self):
        self.assertEqual(self.arn(stage="net_work"), f"arn:aws:iam::{NET_ID}:role/fnx-ue1-network-dns-apply-dev")
        self.assertEqual(self.arn(name="DNS-Dev"), f"arn:aws:iam::{NET_ID}:role/fnx-ue1-network-dns-dev")
        self.assertEqual(self.arn(delimiter=""), f"arn:aws:iam::{NET_ID}:role/fnxue1networkdns-apply-dev")

    def test_attributes_are_context_then_var(self):
        self.assertEqual(self.arn(attributes=["v"], context={"attributes": ["c"]}),
                         f"arn:aws:iam::{NET_ID}:role/fnx-ue1-network-dns-apply-dev-c-v")

    def test_no_account_or_no_fullname_has_no_arn(self):
        self.assertIsNone(self.arn(use_fullname=False))
        role = instance("aws-iam-role", {"name": "x"})
        self.assertIsNone(check_domains.role_arn(role))


if __name__ == "__main__":
    unittest.main()
