from __future__ import annotations

import json
import os
import resource
import signal
import socket
import subprocess
from pathlib import Path

import pytest
from support import (
    LIVE_OUTPUT_FRAGMENT,
    LIVE_OUTPUT_TIMEOUT,
    LIVE_READY_TIMEOUT,
    SCRIPT,
    LoopFixture,
)


@pytest.mark.parametrize(
    "stop_signal",
    (signal.SIGINT, signal.SIGTERM),
    ids=("ctrl-c", "terminate"),
)
def test_interruption_reports_run_and_ticket_records(
    loop_fixture: LoopFixture,
    stop_signal: int,
) -> None:
    ready_listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    ready_listener.bind(("127.0.0.1", 0))
    ready_listener.listen()
    ready_listener.settimeout(LIVE_READY_TIMEOUT)
    env = dict(loop_fixture.env)
    env["IMPLEMENT_LOOP_TEST_LIVE_OUTPUT_FRAGMENT"] = LIVE_OUTPUT_FRAGMENT.decode("ascii")
    env["IMPLEMENT_LOOP_TEST_LIVE_OUTPUT_READY_PORT"] = str(ready_listener.getsockname()[1])
    process: subprocess.Popen[bytes] | None = None
    output = bytearray()

    try:
        process = subprocess.Popen(
            [str(SCRIPT), "1", "--max-iterations", "1"],
            cwd=loop_fixture.repo,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        with ready_listener.accept()[0] as ready_connection:
            ready_connection.settimeout(LIVE_READY_TIMEOUT)
            assert ready_connection.recv(1) == b"R"
        assert process.stdout is not None
        loop_fixture._read_until_output(
            process.stdout.fileno(),
            output,
            LIVE_OUTPUT_FRAGMENT,
            timeout=LIVE_OUTPUT_TIMEOUT,
        )
        attempt_directories = list(
            (loop_fixture.home / ".local/state/implement-loop").glob("run-*/attempt-1-ticket-2")
        )
        assert len(attempt_directories) == 1
        run_directory = attempt_directories[0].parent
        attempt_directory = attempt_directories[0]

        process.send_signal(stop_signal)
        assert process.stdin is not None
        process.stdin.write(b"x")
        process.stdin.flush()
        remaining, _ = process.communicate(timeout=LIVE_READY_TIMEOUT)
        output.extend(remaining)

        assert process.returncode == 130, output.decode("utf-8", errors="replace")
        assert b"Interrupted." in output
        assert f"Run records: {run_directory.resolve()}".encode() in output
        assert f"Ticket #2 records: {attempt_directory.resolve()}".encode() in output
        assert (
            b"This output, the records, and release of the local lock do not confirm shutdown"
            in output
        )
        assert run_directory.is_dir()
        assert attempt_directory.is_dir()
        assert not (run_directory / "active.pid").exists()
        assert not loop_fixture.repository_lock_path().exists()
        outcome = json.loads((attempt_directory / "outcome.json").read_text())
        assert outcome["status"] == "interrupted"
        assert outcome["process"]["exit_code"] is None
        assert outcome["report"]["status"] == "not_evaluated"
        assert outcome["checks"] == {"claim_confirmed": True}
        assert outcome["commit"] is None
        state = loop_fixture.load_state()
        assert len(state["opencode_calls"]) == 1
        agent_log = (attempt_directory / "agent.log").read_bytes()
        assert [json.loads(line)["type"] for line in agent_log.splitlines()] == ["text", "tool_use"]
        assert LIVE_OUTPUT_FRAGMENT in agent_log
    finally:
        if process is not None:
            if process.stdin is not None and not process.stdin.closed:
                try:
                    process.stdin.write(b"x")
                    process.stdin.flush()
                except BrokenPipeError, OSError, ValueError:
                    pass
                try:
                    process.stdin.close()
                except OSError:
                    pass
            try:
                process.wait(timeout=LIVE_READY_TIMEOUT)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                process.wait(timeout=5)
            if process.stdout is not None:
                process.stdout.close()
        ready_listener.close()


def test_missing_report_does_not_close_ticket(loop_fixture: LoopFixture) -> None:
    result, runs = loop_fixture.run_loop(
        "--max-iterations",
        "1",
        extra_env={"IMPLEMENT_LOOP_TEST_RESULT_MODE": "missing"},
    )

    state = loop_fixture.load_state()
    assert result.returncode != 0
    assert state["tickets"]["2"]["state"] == "open"
    assert state["tickets"]["2"]["assignees"] == [{"login": "tester"}]
    assert [event[0] for event in state["events"]] == ["assign"]
    assert len(state["opencode_calls"]) == 1
    assert len(runs) == 1
    attempt = runs[0] / "attempt-1-ticket-2"
    outcome = json.loads((attempt / "outcome.json").read_text())
    assert outcome["status"] == "failed"
    assert outcome["report"]["status"] == "missing"
    assert "did not submit" in outcome["report"]["error"]
    assert b"did not submit a required per-attempt completion report" in result.stderr
    assert b"usage:" in state["opencode_calls"][0]["report_help"].encode().lower()
    assert not (attempt / "completion-result.json").exists()


def test_valid_report_closes_ticket_after_clean_descendant_commit(
    loop_fixture: LoopFixture,
) -> None:
    report_tools = loop_fixture.home / "private report tools"
    report_tools.mkdir()
    result, runs = loop_fixture.run_loop(
        "--max-iterations",
        "1",
        extra_env={
            "OPENCODE_TEST_CONFIG": "inherited-setting",
            "TMPDIR": str(report_tools),
        },
    )

    state = loop_fixture.load_state()
    assert result.returncode == 0, result.stderr.decode()
    assert state["tickets"]["2"]["state"] == "closed"
    assert state["tickets"]["2"]["assignees"] == [{"login": "tester"}]
    assert [event[0] for event in state["events"]] == ["assign", "comment", "close"]
    assert set(state["api_hosts"]) == {"github.com"}
    assert len(runs) == 1
    attempt = runs[0] / "attempt-1-ticket-2"
    metadata = json.loads((attempt / "attempt.json").read_text())
    completion = json.loads((attempt / "completion-result.json").read_text())
    outcome = json.loads((attempt / "outcome.json").read_text())
    assert outcome["status"] == "completed"
    assert outcome["process"]["exit_code"] == 0
    assert outcome["report"]["status"] == "valid"
    assert outcome["checks"] == {
        "claim_confirmed": True,
        "records_persisted": True,
        "report_evidence_valid": True,
        "branch_unchanged": True,
        "checkout_clean": True,
        "head_unchanged_or_descendant": True,
        "ticket_open_exclusively_assigned": True,
        "ticket_closed": True,
    }
    assert outcome["commit"]["after"] == loop_fixture.git("rev-parse", "HEAD")
    assert outcome["closure"]["status"] == "confirmed"
    assert completion["issue"] == 2
    assert completion["attempt_id"] == metadata["attempt_id"]
    call = state["opencode_calls"][0]
    assert completion["attempt_id"] not in call["report_command"]
    assert call["result_initially_absent"]
    assert Path(metadata["result_path"]).is_file()
    assert Path(metadata["result_path"]) == (attempt / "completion-result.json").resolve()
    assert not Path(metadata["result_path"]).is_relative_to(loop_fixture.repo)
    assert Path(call["report_command"]).is_absolute()
    assert call["report_command"] not in str(loop_fixture.repo)
    assert Path(call["report_command"]).parent.parent == report_tools.resolve()
    assert " " in call["report_command"]
    assert call["report_directory_mode"] == 0o700
    assert call["report_command_mode"] == 0o700
    assert call["report_mode"] == 0o600
    assert not Path(call["report_command"]).exists()
    assert "--acceptance-criteria passed --validation passed" in call["prompt"]
    assert "--help" in call["prompt"]
    assert "Attempt ID:" not in call["prompt"]
    assert "write one JSON object" not in call["prompt"]
    assert "commit any new implementation changes locally" in call["prompt"]
    assert "Already-committed work needs no additional or empty commit." in call["prompt"]
    assert "make a new local commit" not in call["prompt"]
    assert call["report_exit_codes"] == [0]
    assert "completed" in call["report_help"]
    assert "blocked" in call["report_help"]
    assert '"$IMPLEMENT_LOOP_REPORT_COMMAND" --help' in call["prompt"]
    normalized_help = " ".join(call["report_help"].split())
    assert "--acceptance-criteria passed --validation passed" in normalized_help
    assert "blocked --reason 'Describe the blocker'" in normalized_help
    assert "blocked --reason 'Describe the blocker'" in call["prompt"]
    assert state["report_observation"] == {
        "ticket_state": "open",
        "events": [["assign", 2, "tester"]],
        "head": loop_fixture.git("rev-parse", "HEAD"),
        "status": "",
    }
    assert call["opencode_config"] == "inherited-setting"
    assert "branch main" in state["events"][2][2]
    assert "HEAD advanced to descendant commit" in state["events"][2][2]
    assert "The wrapper did not push or open a PR" in state["events"][2][2]
    assert outcome["commit"]["after"] == loop_fixture.git("rev-parse", "HEAD")
    assert loop_fixture.git("status", "--porcelain") == ""
    assert (attempt / "agent.log").is_file()
    assert not (runs[0] / "active.pid").exists()

    ticket_endpoint = "repos/test/repo/issues/2"
    assignment_index = state["timeline"].index(
        ["github", "POST", "repos/test/repo/issues/2/assignees"]
    )
    assert state["timeline"][assignment_index + 1] == ["opencode", 2]
    assert (
        sum(call == {"method": "GET", "endpoint": ticket_endpoint} for call in state["api_calls"])
        == 2
    )  # one selection read and one final open/assignee check
    close_index = state["timeline"].index(["github", "PATCH", ticket_endpoint])
    assert not any(
        entry == ["github", "GET", ticket_endpoint]
        for entry in state["timeline"][close_index + 1 :]
    )
    assert [
        (call["method"], call["endpoint"]) for call in state["api_calls"] if call["method"] != "GET"
    ] == [
        ("POST", "repos/test/repo/issues/2/assignees"),
        ("POST", "repos/test/repo/issues/2/comments"),
        ("PATCH", ticket_endpoint),
    ]


def test_report_usage_can_be_rediscovered_after_prompt_loss(loop_fixture: LoopFixture) -> None:
    report_tools = loop_fixture.home / "private report tools"
    report_tools.mkdir()
    result, runs = loop_fixture.run_loop(
        "--max-iterations",
        "1",
        extra_env={
            "IMPLEMENT_LOOP_TEST_RESULT_MODE": "rediscover-report",
            "TMPDIR": str(report_tools),
        },
    )

    state = loop_fixture.load_state()
    attempt = runs[0] / "attempt-1-ticket-2"
    metadata = json.loads((attempt / "attempt.json").read_text())
    report = json.loads((attempt / "completion-result.json").read_text())
    call = state["opencode_calls"][0]
    assert result.returncode == 0, result.stderr.decode()
    assert call["args"][-1] == ""
    assert call["prompt"] == ""
    assert call["report_discovery_source"] == "environment"
    assert " " in call["report_command"]
    assert Path(call["report_command"]).parent.parent == report_tools.resolve()
    assert not Path(call["report_command"]).exists()
    assert call["report_directory_mode"] == 0o700
    assert call["report_command_mode"] == 0o700
    assert "usage:" in call["report_help"].lower()
    assert "completed --acceptance-criteria passed --validation passed" in " ".join(
        call["report_help"].split()
    )
    assert call["report_exit_codes"] == [0]
    assert metadata["attempt_id"] not in call["report_command"]
    assert report == {
        "issue": 2,
        "attempt_id": metadata["attempt_id"],
        "status": "completed",
        "acceptance_criteria": "passed",
        "validation": "passed",
    }
    assert state["tickets"]["2"]["state"] == "closed"
    assert [event[0] for event in state["events"]] == ["assign", "comment", "close"]


def test_identical_completion_reports_are_harmless(loop_fixture: LoopFixture) -> None:
    result, runs = loop_fixture.run_loop(
        "--max-iterations",
        "1",
        extra_env={"IMPLEMENT_LOOP_TEST_RESULT_MODE": "duplicate"},
    )

    state = loop_fixture.load_state()
    report = json.loads((runs[0] / "attempt-1-ticket-2/completion-result.json").read_text())
    assert result.returncode == 0, result.stderr.decode()
    assert state["tickets"]["2"]["state"] == "closed"
    assert [event[0] for event in state["events"]] == ["assign", "comment", "close"]
    assert state["opencode_calls"][0]["report_exit_codes"] == [0, 0]
    assert report["status"] == "completed"


def test_conflicting_completion_reports_preserve_ticket_and_commit(
    loop_fixture: LoopFixture,
) -> None:
    result, runs = loop_fixture.run_loop(
        "--max-iterations",
        "1",
        extra_env={"IMPLEMENT_LOOP_TEST_RESULT_MODE": "conflicting"},
    )

    state = loop_fixture.load_state()
    attempt = runs[0] / "attempt-1-ticket-2"
    report = json.loads((attempt / "completion-result.json").read_text())
    assert result.returncode != 0
    assert b"conflicting completion reports" in result.stderr.lower()
    assert report["status"] == "conflict"
    assert state["tickets"]["2"]["state"] == "open"
    assert state["tickets"]["2"]["assignees"] == [{"login": "tester"}]
    assert [event[0] for event in state["events"]] == ["assign"]
    assert "implementation-2.txt" in loop_fixture.git("show", "--pretty=", "--name-only")
    assert loop_fixture.git("status", "--porcelain") == ""


def test_blocked_report_preserves_reason_and_stops_without_closing_ticket(
    loop_fixture: LoopFixture,
) -> None:
    result, runs = loop_fixture.run_loop(
        "--max-iterations",
        "1",
        extra_env={"IMPLEMENT_LOOP_TEST_RESULT_MODE": "blocked"},
    )

    state = loop_fixture.load_state()
    attempt = runs[0] / "attempt-1-ticket-2"
    expected_reason = "External dependency is unavailable"
    report = json.loads((attempt / "completion-result.json").read_text())
    outcome = json.loads((attempt / "outcome.json").read_text())
    assert result.returncode != 0
    assert expected_reason.encode() in result.stderr
    assert report["status"] == "blocked"
    assert report["reason"] == expected_reason
    assert outcome["status"] == "blocked"
    assert outcome["report"]["status"] == "blocked"
    assert outcome["report"]["reason"] == expected_reason
    assert state["tickets"]["2"]["state"] == "open"
    assert state["tickets"]["2"]["assignees"] == [{"login": "tester"}]
    assert [event[0] for event in state["events"]] == ["assign"]
    assert len(state["opencode_calls"]) == 1
    assert state["opencode_calls"][0]["report_exit_codes"] == [0]
    assert "implementation-2.txt" in loop_fixture.git("show", "--pretty=", "--name-only")
    assert loop_fixture.git("status", "--porcelain") == ""


@pytest.mark.parametrize("mode", ("blocked-invalid-reason", "blocked-placeholder-reason"))
def test_blocked_report_rejects_an_invalid_reason(loop_fixture: LoopFixture, mode: str) -> None:
    result, runs = loop_fixture.run_loop(
        "--max-iterations",
        "1",
        extra_env={"IMPLEMENT_LOOP_TEST_RESULT_MODE": mode},
    )

    state = loop_fixture.load_state()
    attempt = runs[0] / "attempt-1-ticket-2"
    outcome = json.loads((attempt / "outcome.json").read_text())
    assert result.returncode != 0
    assert outcome["report"]["status"] == "missing"
    assert b"did not submit a required per-attempt completion report" in result.stderr
    assert any(
        "at least five non-whitespace characters" in error
        for error in state["opencode_calls"][0]["report_errors"]
    )
    assert state["opencode_calls"][0]["report_exit_codes"] == [1]
    assert state["tickets"]["2"]["state"] == "open"
    assert state["tickets"]["2"]["assignees"] == [{"login": "tester"}]
    assert [event[0] for event in state["events"]] == ["assign"]


def test_identical_blocked_reports_are_harmless(loop_fixture: LoopFixture) -> None:
    result, runs = loop_fixture.run_loop(
        "--max-iterations",
        "1",
        extra_env={"IMPLEMENT_LOOP_TEST_RESULT_MODE": "blocked-duplicate"},
    )

    state = loop_fixture.load_state()
    report = json.loads((runs[0] / "attempt-1-ticket-2/completion-result.json").read_text())
    assert result.returncode != 0
    assert report["status"] == "blocked"
    assert state["opencode_calls"][0]["report_exit_codes"] == [0, 0]
    assert state["tickets"]["2"]["state"] == "open"
    assert [event[0] for event in state["events"]] == ["assign"]


@pytest.mark.parametrize(
    ("mode", "expected_statuses"),
    (
        ("blocked-then-completed", ["blocked", "completed"]),
        ("completed-then-blocked", ["completed", "blocked"]),
    ),
)
def test_blocked_and_completed_reports_conflict_in_either_order(
    loop_fixture: LoopFixture,
    mode: str,
    expected_statuses: list[str],
) -> None:
    result, runs = loop_fixture.run_loop(
        "--max-iterations",
        "1",
        extra_env={"IMPLEMENT_LOOP_TEST_RESULT_MODE": mode},
    )

    state = loop_fixture.load_state()
    attempt = runs[0] / "attempt-1-ticket-2"
    report = json.loads((attempt / "completion-result.json").read_text())
    outcome = json.loads((attempt / "outcome.json").read_text())
    assert result.returncode != 0
    assert b"conflicting completion reports" in result.stderr.lower()
    assert report["status"] == "conflict"
    assert [item["status"] for item in report["reports"]] == expected_statuses
    assert outcome["report"]["status"] == "conflict"
    assert "conflicting completion reports" in outcome["report"]["error"]
    blocked_claims = [item for item in report["reports"] if item["status"] == "blocked"]
    assert len(blocked_claims) == 1
    assert blocked_claims[0]["reason"] in result.stderr.decode()
    assert state["tickets"]["2"]["state"] == "open"
    assert state["tickets"]["2"]["assignees"] == [{"login": "tester"}]
    assert [event[0] for event in state["events"]] == ["assign"]
    assert len(state["opencode_calls"]) == 1
    assert "implementation-2.txt" in loop_fixture.git("show", "--pretty=", "--name-only")
    assert loop_fixture.git("status", "--porcelain") == ""


def test_blocked_reason_is_preserved_when_opencode_also_fails(loop_fixture: LoopFixture) -> None:
    loop_fixture.state["agent_exit"] = 7
    loop_fixture.save_state()

    result, runs = loop_fixture.run_loop(
        "--max-iterations",
        "1",
        extra_env={"IMPLEMENT_LOOP_TEST_RESULT_MODE": "blocked"},
    )

    state = loop_fixture.load_state()
    attempt = runs[0] / "attempt-1-ticket-2"
    outcome = json.loads((attempt / "outcome.json").read_text())
    expected_reason = "External dependency is unavailable"
    assert result.returncode != 0
    assert b"OpenCode exited with status 7" in result.stderr
    assert expected_reason.encode() in result.stderr
    assert outcome["status"] == "failed"
    assert outcome["report"]["status"] == "blocked"
    assert outcome["report"]["reason"] == expected_reason
    assert outcome["process"]["exit_code"] == 7
    assert state["tickets"]["2"]["state"] == "open"
    assert state["tickets"]["2"]["assignees"] == [{"login": "tester"}]
    assert [event[0] for event in state["events"]] == ["assign"]


def test_report_write_failure_is_clear_and_does_not_close_ticket(
    loop_fixture: LoopFixture,
) -> None:
    result, runs = loop_fixture.run_loop(
        "--max-iterations",
        "1",
        extra_env={"IMPLEMENT_LOOP_TEST_RESULT_MODE": "report-write-failure"},
    )

    state = loop_fixture.load_state()
    attempt = runs[0] / "attempt-1-ticket-2"
    assert result.returncode != 0
    assert state["tickets"]["2"]["state"] == "open"
    assert state["tickets"]["2"]["assignees"] == [{"login": "tester"}]
    assert [event[0] for event in state["events"]] == ["assign"]
    assert b"did not submit a required per-attempt completion report" in result.stderr
    assert any(
        "cannot persist completion report" in error.lower()
        for error in state["opencode_calls"][0]["report_errors"]
    )
    outcome = json.loads((attempt / "outcome.json").read_text())
    assert outcome["status"] == "failed"
    assert outcome["report"]["status"] == "missing"
    assert not (attempt / "completion-result.json").exists()
    assert "implementation-2.txt" in loop_fixture.git("show", "--pretty=", "--name-only")
    assert loop_fixture.git("status", "--porcelain") == ""


@pytest.mark.parametrize(
    "mode",
    (
        "malformed",
        "duplicate-field",
        "extra-field",
        "wrong-root",
        "wrong-ticket",
        "wrong-ticket-number",
        "wrong-attempt",
        "wrong-status",
        "failed-acceptance",
        "failed-validation",
    ),
)
def test_invalid_report_never_closes_or_unassigns_ticket(
    loop_fixture: LoopFixture,
    mode: str,
) -> None:
    loop_fixture.state["make_commit"] = False
    loop_fixture.save_state()

    result, runs = loop_fixture.run_loop(
        "--max-iterations",
        "1",
        extra_env={"IMPLEMENT_LOOP_TEST_RESULT_MODE": mode},
    )

    state = loop_fixture.load_state()
    assert result.returncode != 0, result.stdout.decode()
    assert state["tickets"]["2"]["state"] == "open"
    assert state["tickets"]["2"]["assignees"] == [{"login": "tester"}]
    assert [event[0] for event in state["events"]] == ["assign"]
    attempt = runs[-1] / "attempt-1-ticket-2"
    outcome = json.loads((attempt / "outcome.json").read_text())
    assert outcome["report"]["status"] != "valid"
    assert outcome["report"]["error"]
    assert (attempt / "completion-result.json").is_file()


def test_nonzero_opencode_exit_rejects_valid_report(loop_fixture: LoopFixture) -> None:
    loop_fixture.state["agent_exit"] = 7
    loop_fixture.state["make_commit"] = False
    loop_fixture.save_state()

    result, runs = loop_fixture.run_loop("--max-iterations", "1")

    state = loop_fixture.load_state()
    assert result.returncode != 0
    assert len(state["opencode_calls"]) == 1
    assert state["tickets"]["2"]["state"] == "open"
    assert state["tickets"]["2"]["assignees"] == [{"login": "tester"}]
    assert b"OpenCode exited with status 7" in result.stderr
    attempt = runs[-1] / "attempt-1-ticket-2"
    assert f"Run records: {runs[-1].resolve()}".encode() in result.stderr
    assert f"Ticket #2 records: {attempt.resolve()}".encode() in result.stderr
    outcome = json.loads((attempt / "outcome.json").read_text())
    assert outcome["process"]["exit_code"] == 7
    assert outcome["report"]["status"] == "valid"


def test_required_record_persistence_failure_prevents_closure(loop_fixture: LoopFixture) -> None:
    loop_fixture.state["agent_action"] = "break_records"
    loop_fixture.state["make_commit"] = False
    loop_fixture.save_state()

    result, runs = loop_fixture.run_loop("--max-iterations", "1")

    state = loop_fixture.load_state()
    attempt = runs[-1] / "attempt-1-ticket-2"
    assert result.returncode != 0
    assert b"Cannot persist required run record" in result.stderr
    assert state["tickets"]["2"]["state"] == "open"
    assert [event[0] for event in state["events"]] == ["assign"]
    (attempt / "outcome.json").rmdir()


def test_agent_log_write_failure_prevents_closure(loop_fixture: LoopFixture) -> None:
    def limit_file_size() -> None:
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (16_384, 16_384))

    result, runs = loop_fixture.run_loop(
        "--max-iterations",
        "1",
        extra_env={"IMPLEMENT_LOOP_TEST_OUTPUT": "x" * 40_000},
        preexec_fn=limit_file_size,
    )

    state = loop_fixture.load_state()
    attempt = runs[-1] / "attempt-1-ticket-2"
    outcome = json.loads((attempt / "outcome.json").read_text())
    assert result.returncode != 0
    assert b"Unable to persist the complete OpenCode output log" in result.stderr
    assert not outcome["process"]["log_persisted"]
    assert (attempt / "agent.log").stat().st_size <= 16_384
    assert state["tickets"]["2"]["state"] == "open"
    assert [event[0] for event in state["events"]] == ["assign"]


def test_missing_opencode_cli_fails_before_claim(loop_fixture: LoopFixture) -> None:
    limited_bin = loop_fixture.controlled_path_directory("python3", "git", "gh")

    result, runs = loop_fixture.run_loop(extra_env={"PATH": str(limited_bin)})

    loop_fixture.assert_missing_executable_guidance(result, "opencode")
    loop_fixture.assert_missing_executable_stopped_before_run(runs)


def test_rejected_opencode_model_stops_without_retry_or_fallback(loop_fixture: LoopFixture) -> None:
    loop_fixture.state["model_rejected_for"] = "opencode"
    loop_fixture.save_state()

    result, runs = loop_fixture.run_loop("--max-iterations", "1")

    state = loop_fixture.load_state()
    assert result.returncode != 0
    assert len(state["opencode_calls"]) == 1
    assert state["tickets"]["2"]["state"] == "open"
    assert state["tickets"]["2"]["assignees"] == [{"login": "tester"}]
    assert [event[0] for event in state["events"]] == ["assign"]
    attempt = runs[0] / "attempt-1-ticket-2"
    assert json.loads((attempt / "outcome.json").read_text())["process"]["exit_code"] == 1
    assert b"Model unavailable" in (attempt / "agent.log").read_bytes()
