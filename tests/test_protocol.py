"""The exit-code table, the error shape and the task protocol as a whole."""
import ast
import unittest.mock
import unittest

import support
import errors
import jsonschema_lite
import protocol

SCRIPTS = support.ROOT / "scripts"
ERROR_CONSTANTS = {"INTERNAL", "CONFIG", "AUTH", "RATE_LIMIT", "TRANSIENT"}
STOP_HELPERS = {"later", "done"}


def calls(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            yield name, node


def constant_name(node):
    """errors.CONFIG or CONFIG -> "CONFIG"; anything else -> None."""
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "errors":
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return None


class ExitTableTest(unittest.TestCase):
    def test_the_table_has_the_documented_codes(self):
        self.assertEqual({k: (v.code, v.retryable) for k, v in errors.EXITS.items()},
                         {"ok": (0, False), "internal": (1, False), "config": (2, False), "auth": (3, False),
                          "rate_limit": (4, True), "transient": (5, True), "not_ready": (10, True),
                          "nothing_to_do": (11, False)})
        doc = errors.__doc__
        for kind in errors.EXITS.values():
            self.assertRegex(doc, rf"\n  {kind.code}\s+{kind.name}\s")

    def test_every_code_path_takes_its_exit_code_from_the_table(self):
        problems = []
        for path in sorted(SCRIPTS.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            where = path.name
            for node in ast.walk(tree):
                # Only errors.py names exit codes.
                if where != "errors.py" and isinstance(node, ast.Assign):
                    for target in node.targets:
                        if isinstance(target, ast.Name) and target.id.startswith("EXIT"):
                            problems.append(f"{where}:{node.lineno} defines {target.id}")
            for name, node in calls(tree):
                if name == "exit" and where != "brief.py":
                    problems.append(f"{where}:{node.lineno} exits outside brief.py")
                if name == "exit" and node.args and isinstance(node.args[0], ast.Constant):
                    problems.append(f"{where}:{node.lineno} exits with a literal code")
                if name == "BriefError" and where != "errors.py":
                    first = node.args[0] if node.args else None
                    if constant_name(first) not in ERROR_CONSTANTS:
                        problems.append(f"{where}:{node.lineno} BriefError kind {ast.dump(first)[:40]}")
                if name == "Stop" and where != "errors.py":
                    problems.append(f"{where}:{node.lineno} builds Stop directly; use later() or done()")
            # main returns only table codes.
            if where == "cli.py":
                main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
                for ret in (n for n in ast.walk(main) if isinstance(n, ast.Return)):
                    text = ast.unparse(ret.value) if hasattr(ast, "unparse") else ""
                    if text and not (text.startswith("errors.exit_code(") or text.endswith(".code")):
                        problems.append(f"cli.py:{ret.lineno} main returns {text}")
        self.assertEqual(problems, [])

    def test_errors_and_stops_print_the_documented_shape(self):
        err = errors.BriefError(errors.RATE_LIMIT, "slow down", retry_after=60, details={"task_id": "x"})
        self.assertEqual((err.code, err.payload()),
                         (4, {"task_id": "x", "retry_after": 60, "status": "error",
                              "error": {"kind": "rate_limit", "message": "slow down", "retryable": True}}))
        stop = errors.later("awaiting_sleep", "no sleep yet", date="2026-01-10")
        self.assertEqual((stop.code, stop.payload()["status"], stop.payload()["error"]["kind"]),
                         (10, "awaiting_sleep", "not_ready"))
        with self.assertRaises(ValueError):
            errors.BriefError("not_ready", "a stop is not an error")

    def test_usage_errors_and_bugs_use_the_shape_too(self):
        case = support.CliCase("run")
        case.setUp()
        try:
            code, out = case.call("morning")
            self.assertEqual((code, out["status"], out["error"]["kind"]), (2, "error", "config"))
            with unittest.mock.patch("cli.dispatch", side_effect=KeyError("boom")):
                code, out = case.call("morning", "--preview", "--tz", support.TZ)
            self.assertEqual((code, out["error"]["kind"], out["error"]["retryable"]), (1, "internal", False))
        finally:
            case.doCleanups()


class SchemaTest(unittest.TestCase):
    def test_schemas_refuse_inconsistent_results(self):
        result = {"kind": "run_result", "schema_version": 1, "command": "run morning", "status": "needs_agent",
                  "actions_taken": [], "tasks": [], "retry_at": None}
        with self.assertRaises(ValueError):
            jsonschema_lite.validate(result, "run_result")
        jsonschema_lite.validate(dict(result, status="done"), "run_result")
        jsonschema_lite.validate({"decision": "publish", "detail": "x", "suggest": {"activity": "Run", "minutes": "20-30"}},
                                 "submit_input")
        for bad in ({"decision": "maybe"}, {"extra": 1}, {"suggest": {"activity": "Run", "minutes": "half"}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                jsonschema_lite.validate(bad, "submit_input")
        # The program computes the score; an agent's own value is ignored, never a reason to refuse the answer.
        for ignored in (101, 72.5, "high"):
            jsonschema_lite.validate({"decision": "publish", "detail": "x", "recovery_score": ignored}, "submit_input")

    def test_run_result_tasks_follow_the_task_schema(self):
        task_id = "morning_card-2026-01-10-0a1b2c"
        task = {"task_id": task_id, "kind": "morning_card", "for_date": "2026-01-10", "guide": protocol.CARDS_GUIDE,
                "submit": {"command": protocol.submit_command(task_id), "stdin": "one JSON object"},
                "input": protocol.input_shape("morning_card"), "evidence": {}}
        jsonschema_lite.validate(task, "task")
        result ={"kind": "run_result", "schema_version": 1, "command": "run morning", "status": "needs_agent",
                  "actions_taken": [], "tasks": [task], "retry_at": None}
        jsonschema_lite.validate(result, "run_result")
        without_date = {k: v for k, v in task.items() if k != "for_date"}
        chat_default = dict(task, input=dict(task["input"], default_decision="delivered"))
        for bad in (without_date, chat_default):
            with self.subTest(bad=sorted(set(task) ^ set(bad)) or "default_decision"), self.assertRaises(ValueError):
                jsonschema_lite.validate(dict(result, tasks=[bad]), "run_result")

    def test_every_task_kind_documents_its_input(self):
        for kind, (guide, decisions, default) in protocol.TASK_KINDS.items():
            with self.subTest(kind=kind):
                shape = protocol.input_shape(kind)
                self.assertEqual((set(shape["decisions"]), shape["default_decision"]), (set(decisions), default))
                self.assertTrue((support.ROOT / guide).exists())


def schema_keywords(schema, where="$"):
    """(location, keyword) for every keyword of a schema and its subschemas."""
    if not isinstance(schema, dict):
        return
    for key, value in schema.items():
        yield where, key
        if key in ("properties", "$defs"):
            for name, sub in value.items():
                yield from schema_keywords(sub, f"{where}.{key}.{name}")
        elif key in ("allOf", "anyOf", "oneOf"):
            for index, sub in enumerate(value):
                yield from schema_keywords(sub, f"{where}.{key}[{index}]")
        elif key in ("items", "not", "if", "then", "additionalProperties"):
            yield from schema_keywords(value, f"{where}.{key}")


class SchemaKeywordTest(unittest.TestCase):
    """jsonschema_lite ignores keywords it does not know; a schema may only use the ones it enforces."""

    # One instance per keyword that only that keyword refuses.
    REFUSED = {
        "type": ({"type": "string"}, 1),
        "enum": ({"enum": ["a"]}, "b"),
        "const": ({"const": 1}, 2),
        "properties": ({"properties": {"a": {"type": "string"}}}, {"a": 1}),
        "required": ({"required": ["a"]}, {}),
        "additionalProperties": ({"additionalProperties": False}, {"a": 1}),
        "items": ({"items": {"type": "string"}}, [1]),
        "minItems": ({"minItems": 1}, []),
        "maxItems": ({"maxItems": 0}, [1]),
        "minimum": ({"minimum": 1}, 0),
        "maximum": ({"maximum": 1}, 2),
        "minLength": ({"minLength": 2}, "a"),
        "maxLength": ({"maxLength": 1}, "ab"),
        "pattern": ({"pattern": "^a$"}, "b"),
        "allOf": ({"allOf": [{"const": 1}]}, 2),
        "anyOf": ({"anyOf": [{"const": 1}]}, 2),
        "oneOf": ({"oneOf": [{"type": "integer"}, {"minimum": 0}]}, 1),
        "not": ({"not": {"const": 1}}, 1),
        "if": ({"if": {"const": 1}, "then": {"type": "string"}}, 1),
        "then": ({"if": {"const": 1}, "then": {"type": "string"}}, 1),
        "$ref": ({"$ref": "#/$defs/one", "$defs": {"one": {"const": 1}}}, 2),
    }

    def test_every_supported_keyword_is_enforced(self):
        self.assertEqual(set(self.REFUSED), set(jsonschema_lite.KEYWORDS))
        for keyword, (schema, instance) in self.REFUSED.items():
            with self.subTest(keyword=keyword):
                self.assertTrue(jsonschema_lite.errors(instance, schema))

    def test_schemas_use_only_supported_keywords(self):
        allowed = jsonschema_lite.KEYWORDS | jsonschema_lite.ANNOTATIONS
        for path in sorted((support.ROOT / "schemas").glob("*.schema.json")):
            schema = jsonschema_lite.load(path.name[:-len(".schema.json")])
            unknown = [f"{where}.{key}" for where, key in schema_keywords(schema) if key not in allowed]
            self.assertEqual(unknown, [], path.name)
        self.assertEqual([k for _, k in schema_keywords({"if": {"const": 1}, "else": {}})], ["if", "const", "else"])


class ActivityPlanTest(support.CliCase):
    def test_a_plan_without_a_planned_session_is_refused_and_the_task_stays_open(self):
        self.garmin._acts = [support.workout(101, "08:00")]
        task = self.task(self.ok("activity", "--channel", "watch", "--tz", support.TZ, "--now", "2026-01-10T09:00"),
                         "activity_card")
        code, out = self.submit(task, {"detail": "Easy jog done.", "plan": "Tomorrow: long run"},
                                now="2026-01-10T09:01")
        self.assertEqual((code, out["error"]["kind"], out.get("field")), (2, "config", "plan"))
        self.assertEqual(self.bridge.put_calls, [])
        code, out = self.submit(task, {"detail": "Easy jog done."}, now="2026-01-10T09:02")
        self.assertEqual((code, out["actions_taken"][0]["result"]), (0, "published"))


if __name__ == "__main__":
    unittest.main()
