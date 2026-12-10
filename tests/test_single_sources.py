"""Each shared file has one reader in scripts/.

services.json (the saved setup) is read and written only by services.py, and limits.json (the Bridge
contract) only by limits.py. Other modules ask those modules, so a caller cannot skip their checks,
and no module copies a contract number as a literal.
"""
import ast
import json
import unittest

import support

SCRIPTS = support.ROOT / "scripts"
LIMITS = json.loads(support.LIMITS_PATH.read_text(encoding="utf-8"))

# Contract numbers distinctive enough that a literal of that value is a copy of the contract.
DISTINCTIVE = {LIMITS["max_lengths"]["webhook_url"], LIMITS["max_lengths"]["webhook_auth_header"],
               LIMITS["max_sync_response_bytes"], LIMITS["max_card_ttl_seconds"],
               LIMITS["pairing"]["code_ttl_seconds"], LIMITS["offline_threshold_seconds"],
               LIMITS["webhook_cooldown_seconds"]}
# Every contract length: a len() compared with one of these values is a contract check.
LENGTHS = {*LIMITS["max_lengths"].values(), LIMITS["pairing"]["code_length"],
           LIMITS["pairing"]["secret_min_length"], LIMITS["pairing"]["secret_max_length"]}
# The same number with another meaning.
NOT_CONTRACT = {
    ("coach.py", 900): "the slowest plan pace, 15:00 per km",
    ("pairing.py", 900): "the longest `pair --wait`, an assistant choice",
}


def modules(*, besides):
    for path in sorted(SCRIPTS.glob("*.py")):
        if path.name != besides:
            yield path.name, ast.parse(path.read_text(encoding="utf-8"))


def file_names(tree):
    """String constants that name a file (no spaces), like "services.json" or "contracts/limits.json"."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and not any(c.isspace() for c in node.value):
            yield node


def private_uses(tree, module):
    for node in ast.walk(tree):
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == module
                and node.attr.startswith("_")):
            yield node
        if isinstance(node, ast.ImportFrom) and node.module == module:
            yield from (alias for alias in node.names if alias.name.startswith("_"))


class SingleReaderTest(unittest.TestCase):
    def test_only_services_py_reads_or_writes_the_saved_setup(self):
        problems = []
        for name, tree in modules(besides="services.py"):
            problems += [f"{name}:{n.lineno} names {n.value}" for n in file_names(tree)
                         if n.value.rsplit("/", 1)[-1] == "services.json"]
            problems += [f"{name}:{n.lineno} uses a private part of services" for n in private_uses(tree, "services")]
        self.assertEqual(problems, [])

    def test_only_limits_py_reads_the_bridge_contract(self):
        problems = []
        for name, tree in modules(besides="limits.py"):
            problems += [f"{name}:{n.lineno} names {n.value}" for n in file_names(tree)
                         if n.value.rsplit("/", 1)[-1] in ("limits.json", "contracts")]
            problems += [f"{name}:{n.lineno} uses a private part of limits" for n in private_uses(tree, "limits")]
            problems += [f"{name}:{n.lineno} reads limits.json itself" for n in ast.walk(tree)
                         if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "limits"
                         and n.attr in ("load", "PATH")]
        self.assertEqual(problems, [])

    def test_no_module_copies_a_contract_number(self):
        problems = []
        for name, tree in modules(besides="limits.py"):
            for node in ast.walk(tree):
                if (isinstance(node, ast.Constant) and type(node.value) is int and node.value in DISTINCTIVE
                        and (name, node.value) not in NOT_CONTRACT):
                    problems.append(f"{name}:{node.lineno} literal {node.value}")
                if isinstance(node, ast.Compare):
                    parts = [node.left, *node.comparators]
                    if any(isinstance(p, ast.Call) and getattr(p.func, "id", None) == "len" for p in parts):
                        problems += [f"{name}:{node.lineno} len() against {p.value}" for p in parts
                                     if isinstance(p, ast.Constant) and type(p.value) is int and p.value in LENGTHS]
        self.assertEqual(problems, [])

    def test_the_heuristics_catch_a_copy(self):
        tree = ast.parse('MAX = 1024\nok = len(code) == 8\npath = BASE / "services.json"\nservices._path()\n')
        self.assertEqual([n.value for n in file_names(tree) if n.value == "services.json"], ["services.json"])
        self.assertEqual(len(list(private_uses(tree, "services"))), 1)
        self.assertIn(1024, {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)} & DISTINCTIVE)
        self.assertIn(8, LENGTHS)


if __name__ == "__main__":
    unittest.main()
