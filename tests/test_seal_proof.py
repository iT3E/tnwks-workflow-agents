"""The seal proof of the merge check (src/agents/merge_check/seals.py, contract C9 of effort 0012).

Proof holds the rules on data, with no server: one test for each rule and for each refusal. EndToEnd runs
the check of one repository against the fake GitHub and a fake write guard: off by default, no model call
and no content of a sealed file in a log or a post, the head that was read, and a write guard that gives no
whole answer. All values are made up: no file here was sealed.
"""

import copy
import hashlib
import importlib.util
import json
import os
import unittest
from unittest import mock

import support
from agents.merge_check import agent, proofs, scan, seals, tiers
from support import fake_merge_github as fm
from support.cases import PRIVACY_TERM, MergeCheckCase

HAS_YAML = importlib.util.find_spec("yaml") is not None
LIST = "kubernetes/apps/ai/agents/example/agent/config/seal-targets.yaml"
ONE, TWO = "kubernetes/apps/example/app/one.sops.yaml", "kubernetes/apps/example/app/two.sops.yaml"
HOUSE = "kubernetes/apps/house/app/house.sops.yaml"
CARDED = "kubernetes/apps/example/app/carded.sops.yaml"
NEW = "kubernetes/apps/example/new/new.sops.yaml"
CARD = "11111111-2222-4333-8444-555555555555"
KEY = "example-" + "k" * 40
MARKER = "MARKERCIPHERTEXT7741"
TIERS_ON = fm.TIERS + f'\n[sealed]\ntargets = "{LIST}"\n'


def entry(name: str, *paths: str, domain: str = "infra", card: bool = False) -> dict:
    return {"name": name, "domain": domain, "kind": "typed", "copies": [{"path": p} for p in paths], "card": card}


TARGETS = {
    "targets": [
        entry("example", ONE, TWO),
        entry("house", HOUSE, domain="house"),
        entry("carded", CARDED, card=True),
        entry("fresh", NEW),
    ]
}


def sealed(tag: str, at: str = "2026-12-20T10:00:00Z") -> str:
    """A text of the form of a sealed file. tag makes it another file."""
    return (
        "apiVersion: v1\nkind: Secret\nmetadata:\n    name: example\ndata:\n"
        f"    value: ENC[AES256_GCM,data:{MARKER}{tag},iv:x,tag:x,type:str]\n"
        f'sops:\n    lastmodified: "{at}"\n    version: 3.13.3\n'
    )


OLD = "2026-12-01T10:00:00Z"


def row(seq: int, files: dict[str, str], target: str = "example", action: str = "rotate", card=None) -> dict:
    return {
        "seq": seq,
        "at": 1798000000 + seq,
        "request_id": f"00000000-0000-4000-8000-{seq:012d}",
        "action": action,
        "target": target,
        "card_id": card,
        "files": [{"path": p, "sha256": hashlib.sha256(t.encode()).hexdigest()} for p, t in files.items()],
    }


def answer(*rows: dict) -> bytes:
    return json.dumps({"version": 1, "records": list(rows)}).encode()


def tree(files: dict[str, str], modes: dict[str, str] | None = None) -> dict[str, dict]:
    return {p: {"mode": (modes or {}).get(p, "100644"), "sha": seals.blob_sha(t.encode())} for p, t in files.items()}


@unittest.skipUnless(HAS_YAML, "PyYAML is not installed")
class Proof(unittest.TestCase):
    """prove() on data. Each test starts from a rotation of both copies that passes."""

    def setUp(self):
        self.base = {"README.md": "x\n", ONE: sealed("a", OLD), TWO: sealed("b", OLD)}
        self.base |= {HOUSE: sealed("c", OLD), CARDED: sealed("d", OLD)}
        self.main = dict(self.base)
        self.change = {ONE: sealed("A"), TWO: sealed("B")}
        self.removed: list[str] = []
        self.head_modes: dict[str, str] = {}
        self.base_modes: dict[str, str] = {}
        self.rows = [row(3, self.change)]
        self.files: list[dict] | None = None
        self.reads: list[str] = []
        self.asked = 0

    def use(self, change: dict[str, str], *rows: dict) -> None:
        self.change, self.rows = change, list(rows)

    def prove(self, targets=None, read=None) -> seals.Result:
        head = {p: t for p, t in (self.base | self.change).items() if p not in self.removed}
        texts = {"head": head, "main": self.main}
        files = self.files
        if files is None:
            files = [fm.file_entry(p, status="modified" if p in self.base else "added") for p in self.change]
            files += [fm.file_entry(p, status="removed") for p in self.removed]

        def default(path, where):
            self.reads.append(path)
            return texts[where][path].encode() if path in texts[where] else None

        def records():
            self.asked += 1
            return seals.read_records(answer(*self.rows))

        return seals.prove(
            seals.read_targets(targets or TARGETS),
            files,
            tree(head, self.head_modes),
            tree(self.base, self.base_modes),
            tree(self.main),
            read or default,
            records,
        )

    def refused(self, text: str, **kwargs) -> seals.Result:
        result = self.prove(**kwargs)
        self.assertFalse(result.ok, result)
        self.assertFalse(result.retry, result)
        self.assertIn(text, result.reason)
        self.assertNotIn(MARKER, result.reason)
        return result

    def test_all_copies_from_one_seal_pass(self):
        result = self.prove()
        self.assertTrue(result.ok, result)
        self.assertIn("00000000-0000-4000-8000-000000000003", result.reason)
        self.assertEqual(result.main, {p: tree(self.main)[p]["sha"] for p in (ONE, TWO)})

    # 1. Each path is a copy of a target.
    def test_a_sealed_file_outside_the_target_list_is_refused(self):
        other = "kubernetes/apps/example/app/other.sops.yaml"
        files = {**self.change, other: sealed("o")}
        self.use(files, row(3, files))
        self.refused(f"a path that is no copy of a target on the default branch: {other}")

    # 2. No other path.
    def test_another_path_in_the_pull_request_is_refused(self):
        for path in (".changes/unreleased/Changed-1.yaml", "kubernetes/apps/example/app/kustomization.yaml"):
            with self.subTest(path):
                self.change = {ONE: sealed("A"), TWO: sealed("B"), path: "kind: Changed\n"}
                self.refused(f"no copy of a target on the default branch: {path}")

    def test_copies_of_two_targets_are_refused(self):
        files = {**self.change, CARDED: sealed("D")}
        self.use(files, row(3, files, card=CARD))
        self.refused("copies of more than one target")

    def test_a_file_list_that_differs_from_the_trees_is_refused(self):
        entries = [fm.file_entry(p) for p in (ONE, TWO)]
        for files in (entries[:1], [*entries, fm.file_entry("README.md")], []):
            with self.subTest(len(files)):
                self.files = files
                self.refused("the file list and the trees of the pull request do not agree")

    # 3. The bytes of the head, under one request ID.
    def test_a_changed_byte_is_refused(self):
        self.change = {ONE: sealed("A"), TWO: sealed("B") + "\n"}
        self.refused("no seal has the digest of each file under one request ID")

    def test_two_seals_that_each_have_one_file_are_refused(self):
        a, b = {ONE: sealed("A"), TWO: sealed("x")}, {ONE: sealed("y"), TWO: sealed("B")}
        self.use(self.change, row(3, a), row(4, b))
        self.refused("no seal has the digest of each file under one request ID")

    def test_a_seal_of_another_target_does_not_count(self):
        self.rows = [row(3, self.change, target="carded")]
        self.refused("no seal has the digest of each file under one request ID")

    def test_no_record_is_refused(self):
        self.rows = []
        self.refused("no seal has the digest of each file under one request ID")

    def test_bytes_that_are_not_the_blob_of_the_tree_are_refused(self):
        # The digest of what was read is in the records, but the head holds another file.
        for data in (sealed("Z").encode(), None):
            with self.subTest(data is None):
                self.refused("the bytes that were read are not the file of the head", read=lambda p, w, d=data: d)

    # 4. All copies.
    def test_a_missing_copy_is_refused(self):
        self.use({ONE: sealed("A")}, row(3, {ONE: sealed("A"), TWO: sealed("B")}))
        self.refused("not all copies of the target example")

    # 5. Only the newest seal.
    def test_an_old_seal_is_refused_when_a_newer_one_exists(self):
        newer = {ONE: sealed("N"), TWO: sealed("M")}
        self.rows = [row(3, self.change), row(4, newer)]
        self.refused("a newer seal of the target example exists")
        self.use(newer, row(3, self.change), row(4, newer))
        self.assertTrue(self.prove().ok)

    def test_a_newer_seal_of_one_path_under_another_name_is_refused(self):
        self.rows = [row(3, self.change), row(4, {TWO: sealed("M")}, target="renamed")]
        self.refused("a newer seal of the target example exists")

    def test_a_newer_seal_of_another_target_does_not_matter(self):
        self.rows = [row(3, self.change), row(4, {CARDED: sealed("M")}, target="carded", card=CARD)]
        self.assertTrue(self.prove().ok)

    def test_a_file_that_is_not_newer_than_the_one_of_main_is_refused(self):
        for at in ("2026-12-20T10:00:00Z", "2026-12-21T10:00:00Z"):
            with self.subTest(at):
                self.base[TWO] = self.main[TWO] = sealed("b", at)
                self.refused("the file of the default branch is as new or newer")

    def test_a_file_with_no_time_of_its_seal_is_refused(self):
        for text in ("a: 1\n", "sops: 1\n", 'sops:\n  lastmodified: "soon"\n', "a: [\n", "sops: {lastmodified: 7}\n"):
            with self.subTest(text):
                files = {ONE: text, TWO: sealed("B")}
                self.use(files, row(3, files))
                self.refused("a file has no time of its seal")

    def test_main_with_another_file_than_the_base_is_refused(self):
        self.main[TWO] = sealed("other", OLD)
        self.refused("the default branch has another file than the one the head is based on")

    # 6. The card.
    def test_another_domain_needs_a_card(self):
        files = {HOUSE: sealed("C")}
        self.use(files, row(3, files, target="house"))
        self.refused("the seal of the target house needs a card and has none")
        self.rows = [row(3, files, target="house", card=CARD)]
        self.assertTrue(self.prove().ok)

    def test_a_card_in_another_record_does_not_count(self):
        files = {HOUSE: sealed("C")}
        self.use(files, row(2, {HOUSE: sealed("x")}, target="house", card=CARD), row(3, files, target="house"))
        self.refused("needs a card and has none")

    def test_a_target_with_card_true_and_a_create_need_a_card(self):
        files = {CARDED: sealed("D")}
        self.use(files, row(3, files, target="carded"))
        self.refused("needs a card and has none")
        files = {NEW: sealed("E")}
        self.use(files, row(3, files, target="fresh", action="create"))
        self.refused("needs a card and has none")
        self.rows = [row(3, files, target="fresh", action="create", card=CARD)]
        result = self.prove()
        self.assertTrue(result.ok, result)
        self.assertEqual(result.main, {NEW: None})

    def test_the_action_must_fit_the_files_of_main(self):
        self.rows = [row(3, self.change, action="create", card=CARD)]
        self.refused("the action create does not fit")
        files = {NEW: sealed("E")}
        self.use(files, row(3, files, target="fresh", card=CARD))
        self.refused("the action rotate does not fit")

    # 7. Plain files only.
    def test_a_delete_is_refused(self):
        self.use({ONE: sealed("A")}, row(3, {ONE: sealed("A")}))
        self.removed = [TWO]
        self.refused(f"a delete: {TWO}")

    def test_a_rename_is_refused(self):
        self.use({ONE: sealed("A"), NEW: self.base[TWO]}, row(3, self.change))
        self.removed = [TWO]
        self.files = [fm.file_entry(ONE), fm.file_entry(NEW, status="renamed", previous_filename=TWO)]
        self.refused("a rename")

    def test_a_change_of_mode_a_link_and_a_submodule_are_refused(self):
        for mode in ("100755", "120000", "160000", ""):
            with self.subTest(mode):
                self.head_modes, self.base_modes = {TWO: mode}, {}
                self.refused(f"a change of mode, a link or a submodule: {TWO}")
                self.head_modes, self.base_modes = {}, {TWO: mode}
                self.refused(f"a change of mode, a link or a submodule: {TWO}")

    # 9. The write guard.
    def test_a_write_guard_with_no_answer_is_no_pass_and_a_retry(self):
        with mock.patch.object(seals, "read_records", side_effect=seals.SealError("ReadTimeout")):
            result = self.prove()
        self.assertEqual((result.ok, result.retry), (False, True))
        self.assertIn("no record from the write guard (ReadTimeout)", result.reason)

    def test_the_write_guard_is_asked_last(self):
        self.head_modes = {TWO: "100755"}
        self.prove()
        self.assertEqual((self.asked, self.reads), (0, []))


class Answers(unittest.TestCase):
    """The strict read of the answer of the write guard."""

    def test_a_good_answer(self):
        (r,) = seals.read_records(answer(row(3, {ONE: "x"}, card=CARD)))
        self.assertEqual((r.seq, r.target, r.action, r.card_id), (3, "example", "rotate", CARD))
        self.assertEqual(r.files, {ONE: hashlib.sha256(b"x").hexdigest()})

    def test_an_odd_answer_is_an_error(self):
        good = row(3, {ONE: "x"})
        digest = good["files"][0]["sha256"]
        odd = [b"", b"[]", b"null", b"\xff", b"[" * 50000, b'{"version": 1}', answer(good)[:-1]]
        odd += [json.dumps({"version": v, "records": []}).encode() for v in (2, "1", True, None)]
        odd += [json.dumps({"version": 1, "records": r}).encode() for r in ({}, None, ["x"], [[]])]
        odd += [json.dumps({"version": 1, "records": [], "more": 1}).encode()]
        odd += [b'{"version": 1, "records": [], "records": []}']
        for change in (
            {"seq": 0}, {"seq": True}, {"seq": "3"}, {"at": None}, {"request_id": "x"}, {"request_id": None},
            {"action": "card"}, {"action": ["seal"]}, {"target": "Example"}, {"target": None}, {"card_id": ""},
            {"card_id": 1}, {"files": []}, {"files": {}}, {"files": ["x"]}, {"extra": 1},
            {"files": [{"path": ONE, "sha256": digest.upper()}]}, {"files": [{"path": ONE}]},
            {"files": [{"path": "../x", "sha256": digest}]}, {"files": [{"path": ONE, "sha256": digest}] * 2},
            {"files": [{"path": f"a/{n}", "sha256": digest} for n in range(21)]},
        ):  # fmt: skip
            odd.append(answer(good | change))
        odd.append(answer({k: v for k, v in good.items() if k != "card_id"}))
        odd.append(answer(row(4, {ONE: "x"}), row(3, {ONE: "y"})))
        odd.append(answer(row(3, {ONE: "x"}), row(3, {ONE: "y"})))
        odd.append(answer(good, row(4, {ONE: "x"}) | {"request_id": good["request_id"]}))
        for raw in odd:
            with self.subTest(raw[:80]), self.assertRaises(seals.SealError):
                seals.read_records(raw)

    def test_a_target_list_that_is_not_whole_is_an_error(self):
        good = entry("example", ONE)
        lists = [None, [], {"targets": None}, {"targets": [], "more": 1}, {"targets": ["x"]}]
        lists += [{"targets": [good, good]}, {"targets": [good, entry("other", ONE)]}]
        for change in (
            {"name": "Example"}, {"domain": None}, {"card": "false"}, {"card": None}, {"copies": []},
            {"copies": [{}]}, {"copies": [{"path": "a/plain.yaml"}]}, {"copies": [{"path": "../a.sops.yaml"}]},
            {"copies": [{"path": ONE}] * 2},
        ):  # fmt: skip
            lists.append({"targets": [good | change]})
        for data in lists:
            with self.subTest(data), self.assertRaises(ValueError):
                seals.read_targets(data)


class FakeGuard:
    """GET /seals of the write guard. reply is (status, body, headers), or None for no answer."""

    def __init__(self):
        self.reply = (200, answer(), {"content-type": "application/json"})
        self.bearers: list[str] = []
        self.server = support.Server(self.app)

    def give(self, *rows: dict) -> None:
        self.reply = (200, answer(*rows), {"content-type": "application/json"})

    def app(self, handler, method, path, raw):
        self.bearers.append(handler.headers.get("authorization") or "")
        if (method, path) != ("GET", "/seals"):
            return 404, {"reason": "route"}, None
        if self.reply is None:
            handler.connection.close()
            raise ConnectionAbortedError
        return self.reply


@unittest.skipUnless(HAS_YAML, "PyYAML is not installed")
class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.case = MergeCheckCase()
        ctx = self.case.running()
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.gh = self.case.github
        self.guard = FakeGuard()
        self.guard.server.__enter__()
        self.addCleanup(self.guard.server.__exit__, None, None, None)
        env = self.case.env() | {
            "BETTERLEAKS": "/bin/true",
            "MERGE_CHECK_SEAL_URL": self.guard.server.url + "/seals",
            "SEAL_RECORDS_KEY": KEY,
        }
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        self.terms = scan.read_terms(PRIVACY_TERM)
        old = {ONE: sealed("a", OLD), TWO: sealed("b", OLD), LIST: json.dumps(TARGETS), tiers.PATH: TIERS_ON}
        self.new = {ONE: sealed("A"), TWO: sealed("B")}
        self.gh.main |= old
        self.gh.base |= old
        self.gh.head = self.gh.base | self.new
        self.gh.files = [fm.file_entry(p) for p in self.new]
        self.guard.give(row(3, self.new))
        self.asked: list[str] = []

    def run_once(self) -> dict:
        def ask(text, name):
            self.asked.append(text)
            return self.case.answer

        (head,) = agent.run_repo(fm.REPO, self.terms, ask=ask)
        return head

    def held(self, text: str) -> dict:
        head = self.run_once()
        self.assertEqual(head["gate"], "action_required", head)
        self.assertIn(text, head["reason"])
        self.assertEqual(self.asked, [])
        return head

    def test_a_sealed_change_passes_with_no_model_call_and_no_content_anywhere(self):
        with self.assertLogs(level="DEBUG") as logs:
            head = self.run_once()
        self.assertEqual(head["gate"], "success", head)
        self.assertEqual(self.asked, [])
        self.assertEqual(self.guard.bearers, [f"Bearer {KEY}"])
        said = "\n".join(logs.output) + json.dumps(head) + json.dumps(self.gh.posted)
        for part in (MARKER, KEY, *(f["sha256"] for f in row(3, self.new)["files"])):
            self.assertNotIn(part, said)
        g = self.gh.gates()[-1]
        self.assertEqual(g["head_sha"], fm.HEAD)
        # The write guard refuses the merge when the list or a copy changed on the default branch.
        files = json.loads(g["output"]["text"])["files"]
        for path in (LIST, ONE, TWO):
            self.assertEqual(files[path], fm.blob_sha(self.gh.main[path]))

    def test_with_no_sealed_table_the_hold_stays(self):
        for files in (self.gh.main, self.gh.base, self.gh.head):
            files[tiers.PATH] = fm.TIERS
        head = self.held("rule 4: the hard tier: an encrypted file")
        self.assertNotIn("seal record", head["reason"])
        self.assertEqual(self.guard.bearers, [])

    def test_with_no_setting_of_the_read_the_hold_stays(self):
        for name in ("MERGE_CHECK_SEAL_URL", "SEAL_RECORDS_KEY"):
            with self.subTest(name), mock.patch.dict(os.environ, {name: ""}):
                self.held("no record from the write guard (it is not configured)")
        self.assertEqual(self.guard.bearers, [])

    def test_the_table_and_the_list_of_the_head_do_not_count(self):
        # The head turns the proof on for itself, and adds a target for its own file.
        for files in (self.gh.main, self.gh.base):
            files[tiers.PATH] = fm.TIERS
        self.held("an encrypted file")
        for files in (self.gh.main, self.gh.base):
            files[tiers.PATH] = TIERS_ON
        self.gh.main[LIST] = self.gh.base[LIST] = json.dumps({"targets": [entry("house", HOUSE, domain="house")]})
        self.gh.files.append(fm.file_entry(LIST))
        self.held("a path that is no copy of a target on the default branch")

    def test_a_fault_of_the_write_guard_is_no_pass_and_the_next_run_asks_again(self):
        json_type = {"content-type": "application/json"}
        good = answer(row(3, self.new))
        faults = [None, (503, {"reason": "unavailable"}, None), (401, b"", None), (204, b"", None)]
        faults += [(302, b"", {"location": self.guard.server.url + "/other"}), (200, b"x", json_type)]
        faults += [(200, good, {"content-type": "text/html"}), (200, good[:-1], json_type)]
        for fault in faults:
            with self.subTest(fault and fault[0]):
                self.guard.reply = fault
                self.held("no record from the write guard")
                self.assertEqual(self.gh.gates()[-1]["external_id"], "fp:retry")
        self.guard.give(row(3, self.new))
        self.assertEqual(self.run_once()["gate"], "success")

    def test_a_timeout_and_a_large_answer_are_no_pass(self):
        with mock.patch.object(seals.httpx.Client, "stream", side_effect=seals.httpx.ReadTimeout("slow")):
            self.held("no record from the write guard (ReadTimeout)")
        with mock.patch.object(seals, "MAX_ANSWER", 10):
            self.held("its answer is too large")
        with mock.patch.object(seals, "DEADLINE_SECONDS", -1):
            self.held("its answer took too long")

    def test_a_pass_is_decided_again_on_each_run(self):
        self.assertEqual(self.run_once()["result"], "success")
        posts = len(self.gh.posted)
        head = self.run_once()
        self.assertEqual((head["result"], head["gate"], len(self.gh.posted)), ("unchanged", "success", posts))
        self.assertEqual(len(self.guard.bearers), 2)
        # A newer seal of the target: nothing changed on GitHub, and the green gate goes.
        self.guard.give(row(3, self.new), row(4, {ONE: sealed("N"), TWO: sealed("M")}))
        self.held("a newer seal of the target example exists")
        self.assertEqual(self.gh.gates()[-1]["conclusion"], "action_required")

    def test_a_push_during_the_run_gets_no_result_and_needs_a_check_of_its_own(self):
        new = "c3" * 20

        def push():
            self.gh.pull = copy.deepcopy(self.gh.pull)
            self.gh.pull["head"]["sha"] = new

        # The push comes after the run read the list of pull requests.
        self.gh.on_pin = push
        real, self.gh.heads = self.gh.heads, lambda: real() | {fm.HEAD}
        self.assertEqual(self.run_once()["head_sha"], fm.HEAD)
        self.assertEqual({r["head_sha"] for r in self.gh.posted}, {fm.HEAD})
        self.gh.head = self.gh.head | {TWO: sealed("other")}
        self.held("no seal has the digest of each file")
        self.assertEqual(self.gh.gates()[-1]["head_sha"], new)

    def test_the_other_rules_of_the_hard_tier_still_hold(self):
        # A copy on a hard path stays with the owner, whatever its seal is.
        path = "kubernetes/apps/ai/agents/example/agent/config/a.sops.yaml"
        listed = json.dumps({"targets": [entry("example", path)]})
        for files in (self.gh.main, self.gh.base):
            files |= {LIST: listed, path: sealed("a", OLD)}
        self.gh.head = self.gh.base | {path: sealed("A")}
        self.gh.files = [fm.file_entry(path)]
        self.guard.give(row(3, {path: sealed("A")}))
        self.held(f"rule 4: the hard tier: {path} (kubernetes/apps/ai/agents/*/agent/config/)")

    def test_the_scan_still_holds_a_sealed_file(self):
        with mock.patch.dict(os.environ, {"BETTERLEAKS": "/bin/false"}):
            self.held("rule 6")

    def test_a_sealed_file_beside_a_plain_one_goes_to_the_owner(self):
        self.gh.head[fm.PATH] = "spec: {}\n"
        self.gh.files.append(fm.file_entry(fm.PATH))
        self.held(f"no copy of a target on the default branch: {fm.PATH}")


class TierTable(unittest.TestCase):
    def test_the_table_names_a_list_that_only_the_owner_changes(self):
        main = {*fm.MAIN_FILES, LIST, "docs/list.yaml"}
        self.assertEqual(tiers.parse(fm.TIERS, main).seal_targets, "")
        self.assertEqual(tiers.parse(TIERS_ON, main).seal_targets, LIST)
        openclaw = "kubernetes/apps/ai/agents/example/agent/config/openclaw.json"
        for body in ("", "targets = 1", 'targets = "none.yaml"', f'targets = "{LIST}"\nmore = 1',
                     'targets = "docs/list.yaml"', f'targets = "{openclaw}"'):  # fmt: skip
            with self.subTest(body), self.assertRaises(tiers.TierError):
                tiers.parse(f"{fm.TIERS}\n[sealed]\n{body}\n", main)


@unittest.skipUnless(HAS_YAML, "PyYAML is not installed")
class AnyTag(unittest.TestCase):
    """The names of a tree with the tags of an app config (!env_var, !include): flux_names of proofs.py."""

    def test_a_tag_that_yaml_does_not_know_is_read_as_its_value(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app.yaml").write_text(
                "host: !env_var HOST\nlist: !include_dir_list some/dir\nmap: !x {a: 1}\nseq: !y [1, 2]\n"
            )
            (root / "ks.yaml").write_text(
                "apiVersion: kustomize.toolkit.fluxcd.io/v1\nkind: Kustomization\n"
                "metadata: !x\n  name: !y example\nspec: !z\n  targetNamespace: apps\n"
            )
            found = proofs.flux_names(root)
            self.assertEqual(found["kustomizations"], {"flux-system/example"})
            self.assertEqual(found["namespaces"], {"apps"})
            (root / "app.yaml").write_text("a: [\n")
            with self.assertRaises(ValueError):
                proofs.flux_names(root)

    def test_no_tag_makes_an_object(self):
        import yaml

        text = "a: !!python/object/apply:os.getcwd []\nb: !!python/name:os.getcwd x\n"
        self.assertEqual(yaml.load(text, Loader=proofs.any_tag_loader()), {"a": [], "b": "x"})  # noqa: S506


if __name__ == "__main__":
    unittest.main()
