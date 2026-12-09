"""Read-only mail snapshots: fixtures never connect to a real mailbox."""

import importlib.util
import fcntl
import json
import os
import stat
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 18, 12, tzinfo=timezone.utc)


def collector():
    spec = importlib.util.spec_from_file_location("pulse_mail_collect_test", ROOT / "pulse_mail_collect.py")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except FileNotFoundError:
        pytest.fail("The read-only mail collector has not been implemented")
    return module


def envelope(identifier, *, age=1, subject="Weekly newsletter", seen=False, **more):
    return {"id": str(identifier), "subject": subject,
            "from": {"name": "News", "addr": "noreply@example.test"},
            "date": (NOW - timedelta(hours=age)).isoformat(),
            "flags": ["Seen"] if seen else [], "has_attachment": False, **more}


class FakeCLI:
    """A subprocess boundary; unexpected writes fail rather than reaching Himalaya."""

    def __init__(self, pages=None, bodies=None, folders=(), accounts=("fixture",)):
        self.pages = pages or {}
        self.bodies = bodies or {}
        self.folders = list(folders)
        self.accounts = accounts
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append((list(args), kwargs))
        assert args[0] == "himalaya"
        verb = tuple(args[1:3])
        account = args[args.index("-a") + 1] if "-a" in args else "fixture"
        if verb == ("account", "list"):
            value = [{"name": name} for name in self.accounts]
        elif verb == ("folder", "list"):
            value = self.folders
        elif verb == ("envelope", "list"):
            folder = args[args.index("-f") + 1]
            page = int(args[args.index("--page") + 1])
            value = self.pages.get((account, folder, page, args[-1]),
                                   self.pages.get((account, folder, page), []))
        elif verb == ("message", "read"):
            assert "--preview" in args, "Reading must never mark a message Seen"
            folder = args[args.index("-f") + 1]
            value = self.bodies.get((account, folder, args[-1]), "From: sender@example.test\n\nFixture body")
        else:
            pytest.fail(f"Unapproved Himalaya operation: {verb}")
        if isinstance(value, Exception):
            raise value
        if isinstance(value, subprocess.CompletedProcess):
            return value
        return subprocess.CompletedProcess(args, 0, json.dumps(value), "")


def test_pages_are_deduplicated_then_filtered_to_exact_14_and_1_day_windows():
    mail = collector()
    first = [envelope(n, age=2) for n in range(100)]
    second = [envelope(99), envelope("old", age=337), envelope("edge", age=336),
              envelope("yesterday", age=25), envelope("seen", age=1, seen=True),
              envelope("future", age=-1)]
    cli = FakeCLI({("fixture", "INBOX", 1): first, ("fixture", "INBOX", 2): second})
    snapshot = mail.collect_snapshot(["fixture"], now=NOW, runner=cli)
    row = snapshot["accounts"][0]
    assert snapshot["version"] == 1
    assert snapshot["at"] == NOW.isoformat()
    assert snapshot["since"] == (NOW - timedelta(days=14)).isoformat()
    assert snapshot["unread_since"] == (NOW - timedelta(days=1)).isoformat()
    assert (row["name"], row["ok"], row["scanned"], row["complete"]) == ("fixture", True, 103, True)
    assert (row["unread"], row["unread_recent"]) == (102, 100)
    listing = [args for args, _ in cli.calls if args[1:3] == ["envelope", "list"]]
    assert [args[args.index("--page") + 1] for args in listing] == ["1", "2"]
    assert all(args[-1] == "after 2026-11-03 order by date desc" for args in listing)
    assert all(args[args.index("--page-size") + 1] == "100" for args in listing)
    assert all(0 < opts["timeout"] <= 25 and not opts.get("shell", False) for _, opts in cli.calls)


@pytest.mark.parametrize("payload", ["Error: invalid query password=NEVER-LOG", {"error": "SECRET"}, None,
                                     [{"id": "broken", "date": "invalid"}],
                                     subprocess.TimeoutExpired("himalaya", 25, stderr="SECRET"),
                                     subprocess.CompletedProcess([], 1, "SECRET", "password=SECRET")])
def test_bad_account_output_is_not_an_empty_success_or_a_cross_account_failure(payload, capsys):
    mail = collector()
    cli = FakeCLI({("bad", "INBOX", 1): payload,
                   ("good", "INBOX", 1): [envelope("ok")]})
    snapshot = mail.collect_snapshot(["bad", "good"], now=NOW, runner=cli)
    bad, good = snapshot["accounts"]
    assert bad["name"] == "bad" and not bad["ok"] and not bad["complete"]
    assert bad["scanned"] == 0 and bad["messages"] == [] and bad["error"]
    assert good["ok"] and good["scanned"] == 1
    assert "SECRET" not in json.dumps(snapshot) and "NEVER-LOG" not in json.dumps(snapshot)
    assert capsys.readouterr().out == ""


def test_a_failed_later_page_keeps_verified_coverage_but_never_claims_complete():
    mail = collector()
    cli = FakeCLI({("fixture", "INBOX", 1): [envelope(n) for n in range(100)],
                   ("fixture", "INBOX", 2): subprocess.CompletedProcess([], 0, "query-parse error SECRET", "")})
    row = mail.collect_snapshot(["fixture"], now=NOW, runner=cli)["accounts"][0]
    assert row["ok"] and row["scanned"] == 100 and not row["complete"]
    assert row["error"] and "SECRET" not in json.dumps(row)


def test_read_candidates_include_seen_tax_insurance_actions_and_personal_mail_not_only_unread():
    mail = collector()
    items = [envelope("tax", age=40, seen=True, subject="Belastingdienst: nieuw document"),
             envelope("insurance", age=90, seen=True, subject="Uw verzekering 2027"),
             envelope("parking", age=30, seen=True, subject="Bevestiging bezwaar parkeerbelasting"),
             envelope("expiry", age=20, seen=True, subject="Your subscription expires in 3 days"),
             envelope("human", age=26, seen=True, subject="Lunch next week?",
                      **{"from": {"name": "Ana", "addr": "ana@example.test"}}),
             envelope("ci", age=100, subject="GitHub Actions workflow completed"),
             envelope("receipt", age=72, seen=True, subject="Your payment receipt"),
             envelope("recent-news", age=2)]
    cli = FakeCLI({("fixture", "INBOX", 1): items},
                  {("fixture", "INBOX", "tax"): "From: Tax Office\nSubject: Document\n\nPlease review the new document by Friday."})
    row = mail.collect_snapshot(["fixture"], now=NOW, runner=cli)["accounts"][0]
    selected = {item["id"]: item for item in row["messages"]}
    assert {"tax", "insurance", "parking", "expiry", "human", "recent-news"} <= selected.keys()
    assert "ci" not in selected and "receipt" not in selected
    assert not selected["tax"]["unread"] and "review" in selected["tax"]["excerpt"]
    assert selected["tax"]["priority"] > selected["recent-news"]["priority"]
    assert selected["tax"]["at"] == items[0]["date"]
    assert selected["tax"]["flagged"] is False and selected["tax"]["has_attachment"] is False
    assert "completed" not in json.dumps(selected["parking"]).lower()
    assert row["omitted"] == 2 and row["body_failures"] == 0
    reads = [args for args, _ in cli.calls if args[1:3] == ["message", "read"]]
    assert {args[-1] for args in reads} == {"tax", "insurance", "parking", "expiry", "human"}
    assert all("--preview" in args and "--quiet" in args and args[args.index("--output") + 1] == "json"
               for args in reads)


def test_official_action_evidence_outranks_passive_marketing_and_shipping_receipts():
    mail = collector()
    items = [
        envelope("tax", age=120, seen=True, subject="Bericht van Belastingdienst (document ontvangen)",
                 **{"from": {"name": "MijnOverheid", "addr": "noreply@mijn.overheid.nl"}}),
        envelope("promo", age=30, seen=True, subject="Bekijk je zorgverzekering voor 2027",
                 **{"from": {"name": "Insurer", "addr": "nieuws@e.example.test"}}),
        envelope("shipment", age=70, seen=True, subject="Uw bestelling (factuur 123) is verzonden",
                 **{"from": {"name": "Shop", "addr": "tracktrace@example.test"}}),
        envelope("request", age=60, seen=True, subject="Please confirm the appointment by Friday"),
    ]
    cli = FakeCLI({("fixture", "INBOX", 1): items})
    row = mail.collect_snapshot(["fixture"], now=NOW, runner=cli)["accounts"][0]
    selected = {item["id"]: item for item in row["messages"]}
    assert "tax" in selected and "request" in selected
    assert "promo" not in selected and "shipment" not in selected
    assert selected["tax"]["priority"] >= 120


def test_full_body_is_inspected_but_only_redacted_bounded_useful_text_is_retained():
    mail = collector()
    item = envelope("long", subject="Action required " + "document " * 40,
                    **{"from": {"name": "Office " * 40, "addr": "office@example.test"},
                       "flags": ["Seen", "Flagged"], "has_attachment": True})
    body = ("From: Office\nSubject: Sensitive defaults must not become the excerpt\n\n"
            + "Background information. " * 300
            + "\nPlease confirm by Friday 20 November; the deadline is final.\n"
            + "Public guide https://example.test/help?tracking=UNIQUE-TRACKER#PRIVATE-FRAGMENT\n"
            + "Login https://example.test/login/MAGIC-SECRET?token=PRIVATE-TOKEN\n"
            + "Password: HIDDEN-PASSWORD\n"
            + "<script>PRIVATE-SCRIPT-CONTENT</script><p>Tax document attached.</p>")
    cli = FakeCLI({("fixture", "INBOX", 1): [item]}, {("fixture", "INBOX", "long"): body})
    row = mail.collect_snapshot(["fixture"], now=NOW, runner=cli)["accounts"][0]
    message = row["messages"][0]
    saved = json.dumps(row)
    assert "confirm by Friday" in message["excerpt"]
    assert message["excerpt_truncated"] is True and message["body_status"] == "read"
    assert len(message["excerpt"]) <= 1100 and len(message["subject"]) <= 180 and len(message["sender"]) <= 120
    assert message["flagged"] and message["has_attachment"]
    assert "https://example.test/help" in saved
    for secret in ("UNIQUE-TRACKER", "PRIVATE-FRAGMENT", "MAGIC-SECRET", "PRIVATE-TOKEN", "HIDDEN-PASSWORD",
                   "PRIVATE-SCRIPT-CONTENT", "Sensitive defaults"):
        assert secret not in saved


@pytest.mark.parametrize("subject", ["Your verification code is 123456", "OTP 765432", "Reset your password",
                                     "验证码 123456", "Verificatiecode 123456"])
def test_authentication_titles_skip_body_reads_and_do_not_persist_codes(subject):
    mail = collector()
    cli = FakeCLI({("fixture", "INBOX", 1): [envelope("otp", subject=subject, flags=["Flagged"])]})
    row = mail.collect_snapshot(["fixture"], now=NOW, runner=cli)["accounts"][0]
    message = row["messages"][0]
    assert message["body_status"] == "sensitive_skipped" and message["excerpt"] == ""
    assert message["priority"] < 0 and not message["thread_complete"]
    assert not any(args[1:3] == ["message", "read"] for args, _ in cli.calls)
    assert "123456" not in json.dumps(row) and "765432" not in json.dumps(row)


def test_context_reads_earlier_inbox_and_later_localized_sent_bodies_not_just_subjects():
    mail = collector()
    title = 'Parking "case" tax'
    query = f"subject {json.dumps(title)} order by date desc"
    root = envelope("root", age=48, seen=True, subject=title)
    earlier = envelope("older", age=400, seen=True, subject="Re: " + title)
    later = envelope("reply", age=1, seen=True, subject="Re: " + title)
    sent = "[Gmail]/已发邮件"
    cli = FakeCLI({("fixture", "INBOX", 1): [root],
                   ("fixture", "INBOX", 1, query): [root, earlier],
                   ("fixture", sent, 1, query): [later]},
                  {("fixture", "INBOX", "root"): "From: Tax Office\n\nWe confirm receipt of your objection.",
                   ("fixture", "INBOX", "older"): "From: Tax Office\n\nPlease provide your parking permit.",
                   ("fixture", sent, "reply"): "From: Me\n\nI have already supplied the permit. Please await your decision."},
                  folders=[{"name": sent, "desc": "\\HasNoChildren \\Sent"}])
    row = mail.collect_snapshot(["fixture"], now=NOW, runner=cli)["accounts"][0]
    message = row["messages"][0]
    assert row["scanned"] == 1 and row["complete"]
    assert "confirm receipt" in message["excerpt"] and "parking permit" in message["context"]
    assert "already supplied" in message["context"] and sent in message["context"]
    assert message["thread_complete"] and message["context_method"] == "same_subject"
    assert message["context_coverage"] == "INBOX and Sent searched; all matching bodies read"
    assert len(message["context"]) <= 1000
    reads = [args for args, _ in cli.calls if args[1:3] == ["message", "read"]]
    assert {args[-1] for args in reads} == {"root", "older", "reply"}
    assert all("--preview" in args for args in reads)
    assert any(args[-1] == query and args[args.index("-f") + 1] == sent for args, _ in cli.calls)


def test_metadata_and_body_limits_are_independent_and_context_gaps_are_explicit():
    mail = collector()
    items = [envelope(n, subject=f"Action required: case {n}") for n in range(300)]
    title = items[0]["subject"]
    query = f"subject {json.dumps(title)} order by date desc"
    related = [envelope(f"context-{n}", subject=title, age=24 + n) for n in range(100)]
    pages = {("fixture", "INBOX", page + 1): items[page * 100:(page + 1) * 100] for page in range(3)}
    pages[("fixture", "INBOX", 1, query)] = [items[0], *related]
    cli = FakeCLI(pages, {("fixture", "INBOX", "1"): {"error": "PRIVATE-ERROR"}},
                  folders=[{"name": "Sent", "desc": "\\Sent"}])
    row = mail.collect_snapshot(["fixture"], now=NOW, runner=cli)["accounts"][0]
    reads = [args for args, _ in cli.calls if args[1:3] == ["message", "read"]]
    assert len(reads) == 12
    assert len({(args[args.index("-f") + 1], args[-1]) for args in reads}) == 12
    assert row["scanned"] == 300 and not row["complete"]
    assert len(row["messages"]) == 24 and row["omitted"] == 276
    assert row["body_failures"] == 1 and "PRIVATE-ERROR" not in json.dumps(row)
    failed = next(item for item in row["messages"] if item["id"] == "1")
    assert failed["body_status"] == "failed" and failed["excerpt"] == ""
    root = next(item for item in row["messages"] if item["id"] == "0")
    assert not root["thread_complete"] and "budget" in root["context_coverage"].lower()
    assert root["context_truncated"] and len(root["context"]) <= 1000
    assert any(item["body_status"] == "budget_exhausted" for item in row["messages"])


def test_accounts_collect_in_parallel_with_at_most_four_in_flight():
    mail = collector()
    barrier = threading.Barrier(4, timeout=3)
    lock = threading.Lock()
    active = peak = 0
    cli = FakeCLI()

    def concurrent_cli(args, **kwargs):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            barrier.wait()
            return cli(args, **kwargs)
        finally:
            with lock:
                active -= 1

    names = [f"fixture-{n}" for n in range(8)]
    snapshot = mail.collect_snapshot(names, now=NOW, runner=concurrent_cli)
    assert peak == 4
    assert [row["name"] for row in snapshot["accounts"]] == names
    assert all(row["ok"] and row["complete"] for row in snapshot["accounts"])


def test_shared_deadline_prevents_a_slow_account_running_past_the_cron_budget():
    mail = collector()
    elapsed = [0.0]
    cli = FakeCLI({("fixture", "INBOX", 1): [envelope(n, subject=f"Tax document {n}") for n in range(20)]})

    def slow_cli(args, **kwargs):
        if args[1:3] == ["message", "read"]:
            cli.calls.append((list(args), kwargs))
            elapsed[0] += kwargs["timeout"]
            raise subprocess.TimeoutExpired("himalaya", kwargs["timeout"], stderr="PRIVATE")
        return cli(args, **kwargs)

    snapshot = mail.collect_snapshot(["fixture", "queued"], now=NOW, runner=slow_cli,
                                     clock=lambda: elapsed[0])
    assert elapsed[0] <= 150
    reads = [args for args, _ in cli.calls if args[1:3] == ["message", "read"]]
    assert len(reads) == 6
    row = snapshot["accounts"][0]
    assert row["ok"] and row["body_failures"] == 6 and row["complete"]
    assert any(item["body_status"] == "collection_timeout" for item in row["messages"])
    assert {row["name"] for row in snapshot["accounts"]} == {"fixture", "queued"}
    assert "PRIVATE" not in json.dumps(snapshot)


def test_default_account_discovery_is_json_only_deduplicated_and_explicit_scope_skips_discovery():
    mail = collector()
    cli = FakeCLI(accounts=("enfys", "gmail", "privateemail", "qq", "gmail"))
    snapshot = mail.collect_snapshot(now=NOW, runner=cli)
    assert [row["name"] for row in snapshot["accounts"]] == ["enfys", "gmail", "privateemail", "qq"]
    discovery = [args for args, _ in cli.calls if args[1:3] == ["account", "list"]]
    assert len(discovery) == 1 and discovery[0][discovery[0].index("--output") + 1] == "json"
    scoped = FakeCLI(accounts=("other-profile",))
    result = mail.collect_snapshot(["qq", "qq"], now=NOW, runner=scoped)
    assert [row["name"] for row in result["accounts"]] == ["qq"]
    assert not any(args[1:3] == ["account", "list"] for args, _ in scoped.calls)


def test_discovery_failure_produces_current_failure_status_without_old_mail():
    mail = collector()

    def failed_discovery(args, **kwargs):
        return subprocess.CompletedProcess(args, 0, "query parse failed PRIVATE", "PASSWORD")

    snapshot = mail.collect_snapshot(now=NOW, runner=failed_discovery)
    assert snapshot["at"] == NOW.isoformat() and snapshot["accounts"] == []
    assert snapshot["error"] == "invalid_json"
    assert "PRIVATE" not in json.dumps(snapshot) and "PASSWORD" not in json.dumps(snapshot)


def test_cli_home_scope_writes_private_json_atomically_and_prints_no_mail(tmp_path, monkeypatch, capsys):
    mail = collector()
    other = tmp_path / "other-profile"
    target_home = tmp_path / "selected-profile"
    target_home.mkdir()
    target = target_home / "pulse-mail.json"
    target.write_text('{"old": true}')
    target.chmod(0o644)
    monkeypatch.setenv("HERMES_HOME", str(other))
    cli = FakeCLI({("fixture", "INBOX", 1): [envelope("m", subject="Tax document PRIVATE-SUBJECT")]},
                  {("fixture", "INBOX", "m"): "From: Office\n\nPlease review PRIVATE-BODY."})
    real_replace = os.replace
    replaced = []

    def inspect_replace(source, destination):
        assert Path(destination) == target and Path(source).parent == target_home
        assert target.read_text() == '{"old": true}'
        assert stat.S_IMODE(Path(source).stat().st_mode) == 0o600
        assert json.loads(Path(source).read_text())["version"] == 1
        replaced.append((source, destination))
        return real_replace(source, destination)

    monkeypatch.setattr(mail.os, "replace", inspect_replace)
    assert mail.main(["--home", str(target_home), "--accounts", "fixture"], runner=cli, now=NOW) == 0
    snapshot = json.loads(target.read_text())
    assert snapshot["accounts"][0]["scanned"] == 1 and len(replaced) == 1
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert not other.exists()
    assert not list(target_home.glob("*.tmp")) and not list(target_home.glob(".*.tmp"))
    out = capsys.readouterr()
    assert str(target) in out.out and "accounts=1" in out.out and "scanned=1" in out.out
    assert "PRIVATE" not in out.out and out.err == ""


def test_default_home_obeys_hermes_scope_and_all_failed_runs_replace_stale_mail(tmp_path, monkeypatch, capsys):
    mail = collector()
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    target = tmp_path / "pulse-mail.json"
    target.write_text('{"at": "old", "accounts": [{"messages": [{"subject": "stale mail"}]}]}')
    cli = FakeCLI({("fixture", "INBOX", 1): subprocess.CompletedProcess([], 1, "PRIVATE", "PASSWORD")})
    assert mail.main(["--accounts", "fixture"], runner=cli, now=NOW) != 0
    snapshot = json.loads(target.read_text())
    assert snapshot["at"] == NOW.isoformat() and not snapshot["accounts"][0]["ok"]
    assert "stale mail" not in target.read_text()
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert "PRIVATE" not in capsys.readouterr().out


def test_same_home_lock_excludes_collection_but_other_homes_remain_independent(tmp_path, capsys):
    mail = collector()
    lock_path = tmp_path / "pulse-mail.json.lock"
    cli = FakeCLI()
    with lock_path.open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert mail.main(["--home", str(tmp_path), "--accounts", "fixture"], runner=cli, now=NOW) != 0
        assert cli.calls == [] and not (tmp_path / "pulse-mail.json").exists()
        assert mail.main(["--home", str(tmp_path / "independent"), "--accounts", "fixture"], runner=cli, now=NOW) == 0
    assert "collection_locked" in capsys.readouterr().err

    def locked_cli(args, **kwargs):
        with lock_path.open("r+") as probe:
            with pytest.raises(BlockingIOError):
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return cli(args, **kwargs)

    assert mail.main(["--home", str(tmp_path), "--accounts", "fixture"], runner=locked_cli, now=NOW) == 0
    assert stat.S_IMODE(lock_path.stat().st_mode) == 0o600


def test_failed_atomic_replace_preserves_old_snapshot_cleans_temp_and_hides_os_error(tmp_path, monkeypatch, capsys):
    mail = collector()
    target = tmp_path / "pulse-mail.json"
    target.write_text('{"old": true}')

    def fail_replace(source, destination):
        raise OSError("PRIVATE-IO-ERROR")

    monkeypatch.setattr(mail.os, "replace", fail_replace)
    assert mail.main(["--home", str(tmp_path), "--accounts", "fixture"], runner=FakeCLI(), now=NOW) != 0
    assert target.read_text() == '{"old": true}'
    assert not list(tmp_path.glob(".*.tmp"))
    out = capsys.readouterr()
    assert "snapshot_io_failed" in out.err and "PRIVATE" not in out.err and out.out == ""


def test_script_runs_by_absolute_path_from_unrelated_cwd_using_only_fixture_cli(tmp_path):
    binary_dir = tmp_path / "bin"
    binary_dir.mkdir()
    call_log = tmp_path / "fixture-calls.jsonl"
    binary = binary_dir / "himalaya"
    binary.write_text(f"#!{sys.executable}\n" + '''import json, os, sys
from datetime import datetime, timedelta, timezone
args = sys.argv[1:]
with open(os.environ["FIXTURE_CALLS"], "a") as stream:
    stream.write(json.dumps(args) + "\\n")
verb = tuple(args[:2])
assert verb in (("account", "list"), ("folder", "list"), ("envelope", "list"), ("message", "read"))
if verb == ("account", "list"):
    value = [{"name": "fixture"}]
elif verb == ("folder", "list") or (verb == ("envelope", "list") and args[-1].startswith("subject ")):
    value = []
elif verb == ("envelope", "list"):
    assert args[args.index("-a") + 1] == "fixture"
    value = [{"id": "7", "date": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(), "subject": "Tax document PRIVATE",
              "from": {"name": "Office", "addr": "noreply@example.test"}, "flags": ["Seen"]}]
else:
    assert "--preview" in args
    value = "From: Office\\n\\nPlease review PRIVATE-FIXTURE-BODY by Friday."
print(json.dumps(value))
''')
    binary.chmod(0o700)
    home = tmp_path / "fixture-hermes"
    env = {"PATH": str(binary_dir), "HOME": str(tmp_path), "HERMES_HOME": str(home),
           "TMPDIR": str(tmp_path), "FIXTURE_CALLS": str(call_log), "LANG": "C.UTF-8"}
    result = subprocess.run([sys.executable, "-I", str(ROOT / "pulse_mail_collect.py")],
                            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    target = home / "pulse-mail.json"
    assert target.exists(), "Executing the collector path must invoke its CLI"
    snapshot = json.loads(target.read_text())
    assert snapshot["accounts"][0]["messages"][0]["id"] == "7"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert "accounts=1" in result.stdout and "PRIVATE" not in result.stdout and result.stderr == ""
    calls = [json.loads(line) for line in call_log.read_text().splitlines()]
    assert any(args[:2] == ["account", "list"] for args in calls)
    assert all("--preview" in args for args in calls if args[:2] == ["message", "read"])


@pytest.mark.parametrize("changes", [{"id": None}, {"id": "--debug"}, {"subject": {"private": "BAD"}},
                                      {"from": ["not", "an", "address"]}, {"from": {"addr": 9}},
                                      {"date": "2026-11-18T10:00:00"}, {"flags": [None]}])
def test_malformed_envelope_fields_fail_only_their_own_account(changes):
    mail = collector()
    cli = FakeCLI({("bad", "INBOX", 1): [envelope("broken", **changes)],
                   ("good", "INBOX", 1): [envelope("ok")]})
    bad, good = mail.collect_snapshot(["bad", "good"], runner=cli, now=NOW)["accounts"]
    assert not bad["ok"] and bad["error"] == "invalid_envelopes" and not bad["complete"]
    assert good["ok"] and good["scanned"] == 1


def test_recent_unread_uses_instants_not_calendar_dates_and_understands_imap_flags():
    mail = collector()
    cli = FakeCLI({("fixture", "INBOX", 1): [
        envelope("edge", date="2026-11-17T14:00:00+02:00"),
        envelope("older", date="2026-11-17T11:59:59+00:00"),
        envelope("seen", date="2026-11-18T11:59:00+00:00", flags=["\\Seen", "\\Flagged"], subject="Tax document")]})
    row = mail.collect_snapshot(["fixture"], runner=cli, now=NOW)["accounts"][0]
    assert (row["scanned"], row["unread"], row["unread_recent"]) == (3, 2, 1)
    seen = next(message for message in row["messages"] if message["id"] == "seen")
    assert not seen["unread"] and seen["flagged"]
