"""Tests for PERFORMANCE-### rules."""

import pathlib
import textwrap

import pytest

from charmlint._linter import lint
from charmlint._models import Severity
from tests.conftest import write_charm_source, write_charmcraft_yaml

RULE = "PERFORMANCE-001"


def _lint_source(charm_dir: pathlib.Path, source: str):
    write_charmcraft_yaml(charm_dir, {"name": "test"})
    write_charm_source(charm_dir, textwrap.dedent(source))
    return [d for d in lint(charm_dir) if d.rule_id == RULE]


class TestLoggingInLoop:
    """PERFORMANCE-001 — logging calls inside a loop."""

    def test_for_loop_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            import logging

            logger = logging.getLogger(__name__)


            def f(relations):
                for relation in relations:
                    logger.debug("relation %s", relation)
            """,
        )
        assert len(found) == 1
        assert found[0].severity == Severity.INFO
        assert found[0].line == 8
        assert "1 logging call" in found[0].message

    def test_self_logger_over_model_relations_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            class C:
                def f(self):
                    for relation in self.model.relations["metrics"]:
                        self._logger.info("tick")
            """,
        )
        assert len(found) == 1

    def test_units_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def f(relation):
                for unit in relation.units:
                    logger.debug("unit %s", unit)
            """,
        )
        assert len(found) == 1

    def test_while_loop_not_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def f(self):
                while self.more_relations():
                    logger.info("tick")
            """,
        )
        assert found == []

    def test_other_collections_not_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def f(rules, retries):
                for name, rule in rules.items():
                    logger.debug("rule %s", name)
                for attempt in range(retries):
                    logger.warning("attempt %d", attempt)
            """,
        )
        assert found == []

    def test_literal_list_named_after_relation_not_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def f(self):
                for step in [self._ensure_secrets, self._ensure_cluster_relation]:
                    logger.debug("running %s", step)
                    step()
            """,
        )
        assert found == []

    def test_async_for_loop_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            async def f(relations):
                async for relation in relations:
                    logger.debug("relation %s", relation)
            """,
        )
        assert len(found) == 1
        assert found[0].line == 3

    def test_two_loops_give_two_findings(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def f(relations, units):
                for relation in relations:
                    logger.debug("relation %s", relation)
                for unit in units:
                    logger.debug("unit %s", unit)
            """,
        )
        assert [d.line for d in found] == [3, 5]

    @pytest.mark.parametrize("iterable", ["self.meta.relations", "RELATION_NAMES"])
    def test_fixed_size_iterable_not_flagged(self, tmp_charm: pathlib.Path, iterable: str):
        found = _lint_source(
            tmp_charm,
            f"""\
            RELATION_NAMES = ("db", "cache")


            def f(self):
                for name in {iterable}:
                    logger.debug("checking %s", name)
            """,
        )
        assert found == []

    def test_relation_loop_inside_other_loop(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def f(self, endpoints):
                for endpoint in endpoints:
                    logger.info("endpoint")
                    for relation in self.model.relations[endpoint]:
                        logger.info("relation")
            """,
        )
        assert len(found) == 1
        assert found[0].line == 5

    def test_reported_once_per_outermost_loop(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def f(relations):
                for a in relations:
                    logger.info("a")
                    for b in a:
                        logger.info("b")
                        logger.debug("c")
            """,
        )
        assert len(found) == 1
        assert found[0].line == 3
        assert "3 logging calls" in found[0].message

    def test_logging_after_loop_not_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def f(relations):
                for item in relations:
                    process(item)
                logger.info("done")
            """,
        )
        assert found == []

    def test_for_else_not_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def f(relations):
                for item in relations:
                    process(item)
                else:
                    logger.info("no break")
            """,
        )
        assert found == []

    def test_nested_function_not_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def f(relations):
                for item in relations:
                    def callback():
                        logger.info("later")
                    register(callback)
            """,
        )
        assert found == []

    def test_loop_inside_function_in_loop_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def f(relations):
                for item in relations:
                    def callback(relation):
                        for x in relation.units:
                            logger.info("x")
            """,
        )
        assert len(found) == 1
        assert found[0].line == 5

    def test_non_logger_receiver_not_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def f(relations):
                for item in relations:
                    item.debug("x")
                    print(item)
            """,
        )
        assert found == []

    def test_noqa_suppresses(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def f(relations):
                for item in relations:
                    logger.warning("bad")  # charmlint: ignore[PERFORMANCE-001]
            """,
        )
        assert found == []

    def test_except_handler_not_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def f(self):
                for relation in self.model.relations["db"]:
                    try:
                        parse(relation)
                    except ValueError:
                        logger.error("bad data on relation %s", relation.id)
            """,
        )
        assert found == []

    def test_try_body_flagged(self, tmp_charm: pathlib.Path):
        found = _lint_source(
            tmp_charm,
            """\
            def f(self):
                for relation in self.model.relations["db"]:
                    try:
                        logger.debug("parsing %s", relation.id)
                        parse(relation)
                    except ValueError:
                        logger.error("bad data")
            """,
        )
        assert len(found) == 1
        assert "1 logging call" in found[0].message


def _lint_repeated(charm_dir: pathlib.Path, source: str):
    """Lint a charm whose src/charm.py is *source*, returning the PERFORMANCE-002 findings."""
    write_charmcraft_yaml(charm_dir, {"name": "test"})
    write_charm_source(charm_dir, textwrap.dedent(source))
    return [d for d in lint(charm_dir) if d.rule_id == "PERFORMANCE-002"]


class TestRepeatedPebbleState:
    """PERFORMANCE-002 — the same Pebble read made twice in one function."""

    def test_repeated_get_service_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container):
                if not container.get_service("app").is_running():
                    self.log("down")
                self.report(container.get_service("app").current)
            """,
        )
        assert len(findings) == 1
        assert findings[0].severity == Severity.INFO
        assert "container.get_service('app')" in findings[0].message
        assert "_reconcile" in findings[0].message
        assert findings[0].path == "src/charm.py"
        assert findings[0].line == 4

    def test_repeated_get_plan_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container):
                services = container.get_plan().services
                checks = container.get_plan().checks
                return services, checks
            """,
        )
        assert len(findings) == 1
        assert "container.get_plan()" in findings[0].message
        assert "line 2" in findings[0].message
        assert findings[0].line == 3

    def test_attribute_receiver_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            class C:
                def _reconcile(self):
                    a = self._container.get_plan()
                    b = self._container.get_plan()
                    return a, b
            """,
        )
        assert len(findings) == 1
        assert "self._container.get_plan()" in findings[0].message

    def test_three_calls_report_each_repeat(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container):
                a = container.get_plan()
                b = container.get_plan()
                c = container.get_plan()
                return a, b, c
            """,
        )
        assert [d.line for d in findings] == [3, 4]

    def test_single_call_clean(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container):
                plan = container.get_plan()
                return plan.services, plan.checks
            """,
        )
        assert findings == []

    def test_different_services_clean(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container):
                a = container.get_service("app")
                b = container.get_service("worker")
                return a, b
            """,
        )
        assert findings == []

    def test_different_receivers_clean(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, app_container, worker_container):
                a = app_container.get_plan()
                b = worker_container.get_plan()
                return a, b
            """,
        )
        assert findings == []

    def test_computed_service_name_clean(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container, name, other):
                a = container.get_service(name)
                b = container.get_service(other)
                return a, b
            """,
        )
        assert findings == []

    def test_unreadable_receiver_clean(self, tmp_charm: pathlib.Path):
        """A receiver that is itself a call is not known to be the same object."""
        findings = _lint_repeated(
            tmp_charm,
            """\
            class C:
                def _reconcile(self):
                    a = self.unit.get_container("w").get_plan()
                    b = self.unit.get_container("w").get_plan()
                    return a, b
            """,
        )
        assert findings == []

    def test_separate_functions_clean(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            class C:
                def _one(self, container):
                    return container.get_plan()

                def _two(self, container):
                    return container.get_plan()
            """,
        )
        assert findings == []

    def test_nested_function_is_its_own_scope(self, tmp_charm: pathlib.Path):
        """A call in a closure runs per call of the closure, not per outer call."""
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container):
                def ready():
                    return container.get_plan().services

                self.wait(ready)
                return container.get_plan()
            """,
        )
        assert findings == []

    def test_nested_function_repeat_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container):
                def ready():
                    return container.get_plan().services and container.get_plan().checks

                return ready
            """,
        )
        assert len(findings) == 1
        assert "'ready'" in findings[0].message

    def test_alternative_if_branches_clean(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container, flag):
                if flag:
                    plan = container.get_plan()
                else:
                    plan = container.get_plan()
                return plan
            """,
        )
        assert findings == []

    def test_alternative_match_cases_clean(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container, mode):
                match mode:
                    case "a":
                        plan = container.get_plan()
                    case _:
                        plan = container.get_plan()
                return plan
            """,
        )
        assert findings == []

    def test_branch_and_following_statement_flagged(self, tmp_charm: pathlib.Path):
        """One arm of an ``if`` and the code after it do both run."""
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container, flag):
                if flag:
                    self.log(container.get_plan())
                return container.get_plan()
            """,
        )
        assert len(findings) == 1
        assert findings[0].line == 4

    def test_read_after_add_layer_clean(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container, layer):
                current = container.get_plan()
                container.add_layer("app", layer, combine=True)
                updated = container.get_plan()
                return current, updated
            """,
        )
        assert findings == []

    def test_constant_service_name_flagged(self, tmp_charm: pathlib.Path):
        """The service name is nearly always a constant rather than a literal."""
        findings = _lint_repeated(
            tmp_charm,
            """\
            SERVICE = "app"

            def _reconcile(self, container):
                if container.get_service(SERVICE).is_running():
                    self.log("up")
                return container.get_service(SERVICE)
            """,
        )
        assert len(findings) == 1
        assert "container.get_service(SERVICE)" in findings[0].message

    def test_literal_and_constant_names_are_distinct(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            SERVICE = "app"

            def _reconcile(self, container):
                a = container.get_service(SERVICE)
                b = container.get_service("SERVICE")
                return a, b
            """,
        )
        assert findings == []

    def test_receiver_not_named_like_a_container_clean(self, tmp_charm: pathlib.Path):
        """``get_service`` is a common method name on unrelated API clients."""
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _create(self, ranger, name):
                existing = ranger.get_service(name)
                if existing is not None:
                    return existing
                ranger.create_service(name)
                return ranger.get_service(name)
            """,
        )
        assert findings == []

    def test_get_plan_survives_a_restart(self, tmp_charm: pathlib.Path):
        """Restarting a service does not change the plan that describes it."""
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _restart(self, container, name):
                if not container.get_plan().services.get(name):
                    return False
                container.restart(name)
                plan = container.get_plan()
                return plan.services.get(name)
            """,
        )
        assert len(findings) == 1
        assert findings[0].line == 5

    def test_read_after_restart_clean(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container):
                before = container.get_service("app")
                container.restart("app")
                after = container.get_service("app")
                return before, after
            """,
        )
        assert findings == []

    def test_mutation_of_another_container_still_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container, other_container, layer):
                a = container.get_plan()
                other_container.add_layer("app", layer, combine=True)
                b = container.get_plan()
                return a, b
            """,
        )
        assert len(findings) == 1

    def test_read_after_rebinding_the_receiver_clean(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            class C:
                def _reconcile(self):
                    container = self.unit.get_container("first")
                    a = container.get_plan()
                    container = self.unit.get_container("second")
                    b = container.get_plan()
                    return a, b
            """,
        )
        assert findings == []

    def test_repeat_in_a_loop_body_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container, names):
                for name in names:
                    self.log(container.get_plan().services)
                    self.log(container.get_plan().checks)
            """,
        )
        assert len(findings) == 1

    def test_try_body_and_handler_flagged(self, tmp_charm: pathlib.Path):
        """A handler runs after part of the body, so both calls can be made."""
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container):
                try:
                    return container.get_plan()
                except Exception:
                    self.log("retrying")
                    return container.get_plan()
            """,
        )
        assert len(findings) == 1

    def test_annotated_rebinding_clean(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            import ops

            class C(ops.CharmBase):
                def _reconcile(self):
                    container: ops.Container = self.unit.get_container("first")
                    a = container.get_plan()
                    container: ops.Container = self.unit.get_container("second")
                    b = container.get_plan()
                    return a, b
            """,
        )
        assert findings == []

    def test_unexpected_arguments_clean(self, tmp_charm: pathlib.Path):
        """Neither call has the signature of the ops method, so neither is one."""
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container):
                a = container.get_service("app", "extra")
                b = container.get_service("app", "extra")
                c = container.get_service("app", timeout=5)
                d = container.get_service("app", timeout=5)
                e = container.get_plan("app")
                f = container.get_plan("app")
                return a, b, c, d, e, f
            """,
        )
        assert findings == []

    def test_other_reads_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container):
                a = container.get_services()
                b = container.get_services()
                c = container.get_checks("up", level=LEVEL)
                d = container.get_checks("up", level=LEVEL)
                e = container.get_check("up")
                f = container.get_check("up")
                return a, b, c, d, e, f
            """,
        )
        assert [d.line for d in findings] == [3, 5, 7]
        assert "container.get_checks('up', level=LEVEL)" in findings[1].message

    def test_keyword_spelling_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container):
                a = container.get_service(service_name=SERVICE)
                b = container.get_service(service_name=SERVICE)
                return a, b
            """,
        )
        assert len(findings) == 1

    def test_uncomparable_argument_clean(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container):
                a = container.get_service(f"{NAME}-app")
                b = container.get_service(f"{NAME}-app")
                c = container.get_checks(level=levels[0])
                d = container.get_checks(level=levels[0])
                return a, b, c, d
            """,
        )
        assert findings == []

    def test_unrelated_methods_clean(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container):
                a = container.get_notices()
                b = container.get_notices()
                c = container.exists("/etc/app")
                d = container.exists("/etc/app")
                return a, b, c, d
            """,
        )
        assert findings == []

    def test_check_mutation_clears(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container):
                before = container.get_check("up")
                container.start_checks("up")
                after = container.get_check("up")
                return before, after
            """,
        )
        assert findings == []

    def test_service_mutation_keeps_plan(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container):
                before = container.get_plan()
                container.restart("app")
                after = container.get_plan()
                return before, after
            """,
        )
        assert len(findings) == 1

    def test_for_rebind_clears(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container):
                first = container.get_plan()
                for container in self.unit.containers.values():
                    print(container.get_plan())
                return first
            """,
        )
        assert findings == []

    def test_with_rebind_clears(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container):
                first = container.get_plan()
                with pick() as container:
                    print(container.get_plan())
                return first
            """,
        )
        assert findings == []

    def test_walrus_rebind_clears(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container):
                first = container.get_plan()
                if (container := pick()) is not None:
                    print(container.get_plan())
                return first
            """,
        )
        assert findings == []

    def test_tuple_rebind_clears(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container):
                first = container.get_plan()
                container, name = pick()
                return first, name, container.get_plan()
            """,
        )
        assert findings == []

    def test_container_passed_to_helper_clears(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container):
                before = container.get_plan()
                self._push_layer(container)
                after = container.get_plan()
                return before, after
            """,
        )
        assert findings == []

    def test_self_method_clears_self_container(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            class C:
                def _reconcile(self):
                    before = self._container.get_plan()
                    self._push_layer()
                    after = self._container.get_plan()
                    return before, after
            """,
        )
        assert findings == []

    def test_self_method_keeps_local_container(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            class C:
                def _reconcile(self, container):
                    before = container.get_plan()
                    self._log()
                    after = container.get_plan()
                    return before, after
            """,
        )
        assert len(findings) == 1

    def test_self_method_clears_local_taken_from_self(self, tmp_charm: pathlib.Path):
        """A local assigned from ``self`` is as reachable by a method as ``self._container``."""
        findings = _lint_repeated(
            tmp_charm,
            """\
            class C:
                def _reconcile(self):
                    container = self.unit.get_container("app")
                    before = container.get_plan()
                    self._push_layer()
                    after = container.get_plan()
                    return before, after
            """,
        )
        assert findings == []

    def test_local_taken_from_self_flagged_without_a_method_call(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            class C:
                def _reconcile(self):
                    container = self.unit.get_container("app")
                    services = container.get_services()
                    for name in self._names:
                        if container.get_services()[name].is_running():
                            return True
                    return bool(services)
            """,
        )
        assert [d.line for d in findings] == [6]

    def test_keyword_argument_rebind_clears(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container, name, other):
                a = container.get_service(service_name=name)
                name = other
                b = container.get_service(service_name=name)
                return a, b
            """,
        )
        assert findings == []

    @pytest.mark.parametrize("leave", ["return None", "raise RuntimeError", "continue", "break"])
    def test_branch_that_leaves_is_an_alternative(self, tmp_charm: pathlib.Path, leave: str):
        """A guard that reads and leaves never runs together with the code after it."""
        findings = _lint_repeated(
            tmp_charm,
            f"""\
            def _reconcile(self, container, flags):
                for flag in flags:
                    if flag:
                        self.log(container.get_plan())
                        {leave}
                    self.report(container.get_plan())
            """,
        )
        assert findings == []

    def test_else_that_leaves_is_an_alternative(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container, flag):
                if flag:
                    self.log("ready")
                else:
                    self.log(container.get_plan())
                    return None
                return container.get_plan()
            """,
        )
        assert findings == []

    def test_repeat_after_a_guard_that_leaves_flagged(self, tmp_charm: pathlib.Path):
        """Leaving in the guard excuses the guard's read, not the two after it."""
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container, flag):
                if flag:
                    self.log(container.get_plan())
                    return None
                services = container.get_plan().services
                checks = container.get_plan().checks
                return services, checks
            """,
        )
        assert [d.line for d in findings] == [6]
        assert "line 5" in findings[0].message

    def test_read_before_a_guard_that_leaves_flagged(self, tmp_charm: pathlib.Path):
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _reconcile(self, container, flag):
                plan = container.get_plan()
                if flag:
                    return plan
                return container.get_plan()
            """,
        )
        assert [d.line for d in findings] == [5]

    @pytest.mark.parametrize("sleep", ["time.sleep(1)", "sleep(1)"])
    @pytest.mark.parametrize(
        "read", ["get_service('app')", "get_services()", "get_checks()", "get_check('up')"]
    )
    def test_polling_after_sleep_clean(self, tmp_charm: pathlib.Path, sleep: str, read: str):
        """Service and check status changes on its own, so a look after waiting is new."""
        findings = _lint_repeated(
            tmp_charm,
            f"""\
            def _wait(self, container):
                state = container.{read}
                while not self.ready(state):
                    {sleep}
                    state = container.{read}
            """,
        )
        assert findings == []

    def test_plan_survives_a_sleep(self, tmp_charm: pathlib.Path):
        """The plan only changes when a layer is added, however long the wait."""
        findings = _lint_repeated(
            tmp_charm,
            """\
            def _wait(self, container):
                before = container.get_plan()
                time.sleep(1)
                after = container.get_plan()
                return before, after
            """,
        )
        assert len(findings) == 1

    def test_vendored_lib_skipped(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        lib_dir = tmp_charm / "lib" / "charms" / "someone" / "v0"
        lib_dir.mkdir(parents=True)
        (lib_dir / "helper.py").write_text(
            textwrap.dedent("""\
                def check(container):
                    return container.get_plan(), container.get_plan()
            """)
        )
        report = lint(tmp_charm)
        assert "PERFORMANCE-002" not in {d.rule_id for d in report}

    def test_own_published_lib_checked(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "my-charm"})
        lib_dir = tmp_charm / "lib" / "charms" / "my_charm" / "v0"
        lib_dir.mkdir(parents=True)
        (lib_dir / "helper.py").write_text(
            textwrap.dedent("""\
                def check(container):
                    return container.get_plan(), container.get_plan()
            """)
        )
        findings = [d for d in lint(tmp_charm) if d.rule_id == "PERFORMANCE-002"]
        assert len(findings) == 1
        assert findings[0].path == "lib/charms/my_charm/v0/helper.py"

    def test_tests_not_checked(self, tmp_charm: pathlib.Path):
        write_charmcraft_yaml(tmp_charm, {"name": "test"})
        unit = tmp_charm / "tests" / "unit"
        unit.mkdir(parents=True)
        (unit / "test_charm.py").write_text(
            textwrap.dedent("""\
                def test_plan(container):
                    assert container.get_plan() == container.get_plan()
            """)
        )
        assert "PERFORMANCE-002" not in {d.rule_id for d in lint(tmp_charm)}
