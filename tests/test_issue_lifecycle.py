from __future__ import annotations

import json

import pytest
from support import LoopFixture


def test_missing_native_blocker_metadata_fails_closed(loop_fixture: LoopFixture) -> None:
    loop_fixture.state["tickets"]["2"].pop("issue_dependencies_summary")
    loop_fixture.save_state()

    result, _ = loop_fixture.run_loop()

    state = loop_fixture.load_state()
    assert result.returncode != 0
    assert b"missing readable native dependency data" in result.stderr
    assert state["events"] == []
    assert state["opencode_calls"] == []


@pytest.mark.parametrize(
    "malformed_case",
    (
        "missing_parent_repository",
        "non_integer_blocker_count",
        "boolean_child_number",
        "missing_ticket_labels",
    ),
)
def test_malformed_issue_metadata_fails_closed_before_claim(
    loop_fixture: LoopFixture,
    malformed_case: str,
) -> None:
    if malformed_case == "missing_parent_repository":
        loop_fixture.state["spec"].pop("repository_url")
    elif malformed_case == "non_integer_blocker_count":
        loop_fixture.state["tickets"]["2"]["issue_dependencies_summary"]["blocked_by"] = True
    elif malformed_case == "missing_ticket_labels":
        loop_fixture.state["tickets"]["2"].pop("labels")
    else:
        loop_fixture.state["children"][0]["number"] = True
    loop_fixture.save_state()

    result, _ = loop_fixture.run_loop()

    state = loop_fixture.load_state()
    assert result.returncode != 0
    assert state["tickets"]["2"]["assignees"] == []
    assert state["events"] == []
    assert state["opencode_calls"] == []


def test_failed_required_queue_read_stops_before_claim(loop_fixture: LoopFixture) -> None:
    loop_fixture.add_ticket(3)
    loop_fixture.state["api_failure_endpoint"] = "repos/test/repo/issues/1/sub_issues?per_page=100"
    loop_fixture.save_state()

    result, _ = loop_fixture.run_loop("--max-iterations", "2")

    state = loop_fixture.load_state()
    assert result.returncode != 0
    assert b"simulated required GitHub API read failure" in result.stderr
    assert state["events"] == []
    assert state["opencode_calls"] == []
    assert state["tickets"]["2"]["assignees"] == []
    assert state["tickets"]["3"]["assignees"] == []


def test_preparation_failure_reports_ticket_records_before_metadata_exists(
    loop_fixture: LoopFixture,
) -> None:
    loop_fixture.state["api_failure_endpoint"] = "repos/test/repo/issues/2/comments?per_page=100"
    loop_fixture.save_state()

    result, runs = loop_fixture.run_loop()

    attempt = runs[0] / "attempt-1-ticket-2"
    assert result.returncode == 1, result.stderr.decode()
    assert b"simulated required GitHub API read failure" in result.stderr
    assert b"may already be closed" not in result.stderr
    assert f"Run records: {runs[0].resolve()}".encode() in result.stderr
    assert (
        f"Ticket #2 records (no harness invocation started): {attempt.resolve()}".encode()
        in result.stderr
    )
    assert attempt.is_dir()
    assert list(attempt.iterdir()) == []
    state = loop_fixture.load_state()
    assert state["events"] == []
    assert state["opencode_calls"] == []


def test_opencode_log_creation_failure_reports_no_invocation_started(
    loop_fixture: LoopFixture,
) -> None:
    loop_fixture.state["precreate_agent_log_before_invocation"] = True
    loop_fixture.save_state()

    result, runs = loop_fixture.run_loop()

    attempt = runs[0] / "attempt-1-ticket-2"
    assert result.returncode == 1, result.stderr.decode()
    assert b"Cannot create private OpenCode output log" in result.stderr
    assert f"Run records: {runs[0].resolve()}".encode() in result.stderr
    assert (
        f"Ticket #2 records (no harness invocation started): {attempt.resolve()}".encode()
        in result.stderr
    )
    state = loop_fixture.load_state()
    assert state["opencode_calls"] == []
    assert state["tickets"]["2"]["assignees"] == [{"login": "tester"}]
    assert (attempt / "agent.log").read_text() == "preexisting log record\n"


def test_opencode_spawn_failure_reports_no_invocation_started(loop_fixture: LoopFixture) -> None:
    loop_fixture.state["remove_opencode_before_invocation"] = True
    loop_fixture.save_state()
    spawn_bin = loop_fixture.controlled_path_directory("python3", "git", "gh", "opencode")

    result, runs = loop_fixture.run_loop(extra_env={"PATH": str(spawn_bin)})

    attempt = runs[0] / "attempt-1-ticket-2"
    assert result.returncode == 1, result.stderr.decode()
    assert b"OpenCode could not be started" in result.stderr
    assert f"Run records: {runs[0].resolve()}".encode() in result.stderr
    assert (
        f"Ticket #2 records (no harness invocation started): {attempt.resolve()}".encode()
        in result.stderr
    )
    state = loop_fixture.load_state()
    assert state["opencode_calls"] == []
    assert state["tickets"]["2"]["assignees"] == [{"login": "tester"}]
    outcome = json.loads((attempt / "outcome.json").read_text())
    assert outcome["status"] == "failed"
    assert outcome["process"]["exit_code"] is None
    assert "could not be started" in outcome["process"]["spawn_error"]


def test_queue_refresh_failure_does_not_report_completed_ticket_records(
    loop_fixture: LoopFixture,
) -> None:
    loop_fixture.add_ticket(3)
    loop_fixture.state["fail_queue_refresh_after_close"] = True
    loop_fixture.save_state()

    result, runs = loop_fixture.run_loop("--max-iterations", "2")

    state = loop_fixture.load_state()
    assert result.returncode == 1, result.stderr.decode()
    assert b"simulated required GitHub API read failure" in result.stderr
    assert f"Run records: {runs[0].resolve()}".encode() in result.stderr
    assert b"Ticket #2 records" not in result.stderr
    assert b"Ticket #3 records" not in result.stderr
    assert (runs[0] / "attempt-1-ticket-2").is_dir()
    assert state["tickets"]["2"]["state"] == "closed"
    assert state["tickets"]["3"]["assignees"] == []
    assert [call["ticket"] for call in state["opencode_calls"]] == [2]


def test_failed_preclosure_read_preserves_work_and_stops_the_queue(
    loop_fixture: LoopFixture,
) -> None:
    loop_fixture.add_ticket(3)
    loop_fixture.state["fail_preclosure_read_after_harness"] = True
    loop_fixture.save_state()

    result, runs = loop_fixture.run_loop("--max-iterations", "2")

    state = loop_fixture.load_state()
    attempt = runs[0] / "attempt-1-ticket-2"
    assert result.returncode != 0
    assert b"simulated required issue read failure" in result.stderr
    assert b"may already be closed" not in result.stderr
    assert [call["ticket"] for call in state["opencode_calls"]] == [2]
    assert state["tickets"]["2"]["state"] == "open"
    assert state["tickets"]["2"]["assignees"] == [{"login": "tester"}]
    assert state["tickets"]["3"]["assignees"] == []
    assert [event[0] for event in state["events"]] == ["assign"]
    outcome = json.loads((attempt / "outcome.json").read_text())
    assert outcome["status"] == "failed"
    assert outcome["process"]["exit_code"] == 0
    assert outcome["report"]["status"] == "valid"
    assert outcome["checks"]["status"] == "failed"
    assert "simulated required issue read failure" in outcome["checks"]["diagnostic"]
    assert "implementation-2.txt" in loop_fixture.git("show", "--pretty=", "--name-only")


def test_unconfirmed_closure_response_does_not_fetch_again_or_start_another_ticket(
    loop_fixture: LoopFixture,
) -> None:
    loop_fixture.add_ticket(3)
    loop_fixture.state["close_response_unconfirmed"] = True
    loop_fixture.save_state()

    result, runs = loop_fixture.run_loop("--max-iterations", "2")

    state = loop_fixture.load_state()
    attempt = runs[0] / "attempt-1-ticket-2"
    assert result.returncode != 0
    assert b"GitHub did not confirm ticket #2 was closed" in result.stderr
    assert b"closure of ticket #2 may have taken effect" in result.stderr
    assert [call["ticket"] for call in state["opencode_calls"]] == [2]
    assert state["tickets"]["2"]["state"] == "closed"
    assert state["tickets"]["2"]["assignees"] == [{"login": "tester"}]
    assert state["tickets"]["3"]["state"] == "open"
    assert state["tickets"]["3"]["assignees"] == []
    assert [event[0] for event in state["events"]] == ["assign", "comment", "close"]
    ticket_endpoint = "repos/test/repo/issues/2"
    close_index = state["timeline"].index(["github", "PATCH", ticket_endpoint])
    assert not any(
        entry == ["github", "GET", ticket_endpoint]
        for entry in state["timeline"][close_index + 1 :]
    )
    outcome = json.loads((attempt / "outcome.json").read_text())
    assert outcome["closure"]["status"] == "uncertain"
    assert "Implemented locally by implement-loop" in outcome["closure"]["comment"]


def test_cross_repository_child_fails_closed(loop_fixture: LoopFixture) -> None:
    loop_fixture.state["children"][0]["repository_url"] = "https://api.github.com/repos/other/repo"
    loop_fixture.save_state()

    result, _ = loop_fixture.run_loop()

    state = loop_fixture.load_state()
    assert result.returncode != 0
    assert b"cross-repository children are not supported" in result.stderr
    assert state["events"] == []
    assert state["opencode_calls"] == []


@pytest.mark.parametrize("name", ("parent", "child"))
def test_pull_requests_cannot_be_used_as_parent_specs_or_children(
    loop_fixture: LoopFixture,
    name: str,
) -> None:
    if name == "parent":
        loop_fixture.state["spec"]["pull_request"] = {"url": "pull/1"}
    else:
        loop_fixture.state["children"][0]["pull_request"] = {"url": "pull/2"}
    loop_fixture.save_state()

    result, _ = loop_fixture.run_loop()

    state = loop_fixture.load_state()
    assert result.returncode != 0
    assert b"pull request, not an issue" in result.stderr
    assert state["events"] == []
    assert state["opencode_calls"] == []


@pytest.mark.parametrize(
    "response_mode",
    ("extra_assignee", "missing_assignees", "wrong_assignee"),
)
def test_unconfirmed_claim_response_stops_before_harness(
    loop_fixture: LoopFixture,
    response_mode: str,
) -> None:
    if response_mode == "extra_assignee":
        loop_fixture.state["claim_conflict"] = True
    else:
        loop_fixture.state["claim_response"] = response_mode
    loop_fixture.save_state()

    result, _ = loop_fixture.run_loop()

    state = loop_fixture.load_state()
    assert result.returncode != 0
    assert b"did not confirm" in result.stderr
    assert b"Assignment of ticket #2 may have taken effect" in result.stderr
    assert state["opencode_calls"] == []
    assert [event[0] for event in state["events"]] == ["assign"]
    ticket_reads_after_claim = [
        call
        for call in state["api_calls"][
            next(
                index
                for index, call in enumerate(state["api_calls"])
                if call["endpoint"] == "repos/test/repo/issues/2/assignees"
            )
            + 1 :
        ]
        if call["method"] == "GET"
    ]
    assert ticket_reads_after_claim == []
    if response_mode == "extra_assignee":
        assert state["tickets"]["2"]["assignees"] == [
            {"login": "tester"},
            {"login": "other"},
        ]
    else:
        assert state["tickets"]["2"]["assignees"] == [{"login": "tester"}]


@pytest.mark.parametrize("failure_mode", ("before_write", "after_write"))
def test_failed_claim_writes_stop_without_rolling_back_partial_assignment(
    loop_fixture: LoopFixture,
    failure_mode: str,
) -> None:
    loop_fixture.add_ticket(3)
    failure_detail = (
        f"simulated GitHub claim failure {failure_mode.replace('_', ' ')}\nadditional stderr detail"
    )
    loop_fixture.state["claim_failure"] = failure_mode
    loop_fixture.state["claim_failure_detail"] = failure_detail
    loop_fixture.save_state()

    result, runs = loop_fixture.run_loop("--max-iterations", "2")

    state = loop_fixture.load_state()
    attempt = runs[0] / "attempt-1-ticket-2"
    assert result.returncode != 0
    assert failure_detail.encode() in result.stderr
    assert (
        b"Assignment of ticket #2 may have taken effect. "
        b"Inspect ticket #2's live GitHub state before rerunning." in result.stderr
    )
    assert f"Run records: {runs[0].resolve()}".encode() in result.stderr
    assert (
        f"Ticket #2 records (no harness invocation started): {attempt.resolve()}".encode()
        in result.stderr
    )
    assert (
        b"Any existing checkout changes, commits, and assignments were left in place"
        in result.stderr
    )
    assert b"Before rerunning, verify that any potentially running harness" in result.stderr
    assert state["opencode_calls"] == []
    assert state["tickets"]["2"]["state"] == "open"
    assert state["tickets"]["3"]["state"] == "open"
    assert state["tickets"]["3"]["assignees"] == []
    assert state["tickets"]["2"]["assignees"] == (
        [] if failure_mode == "before_write" else [{"login": "tester"}]
    )
    assert [event[0] for event in state["events"]] == (
        [] if failure_mode == "before_write" else ["assign"]
    )
    assert (attempt / "attempt.json").is_file()


def test_blocker_added_during_claim_does_not_repeat_selection_checks(
    loop_fixture: LoopFixture,
) -> None:
    loop_fixture.state["claim_blocker"] = True
    loop_fixture.save_state()

    result, _ = loop_fixture.run_loop()

    state = loop_fixture.load_state()
    assert result.returncode == 0, result.stderr.decode()
    assert state["tickets"]["2"]["issue_dependencies_summary"]["blocked_by"] == 1
    assert state["tickets"]["2"]["assignees"] == [{"login": "tester"}]
    assert [call["ticket"] for call in state["opencode_calls"]] == [2]
    assert state["tickets"]["2"]["state"] == "closed"
    assignment_index = state["timeline"].index(
        ["github", "POST", "repos/test/repo/issues/2/assignees"]
    )
    assert state["timeline"][assignment_index + 1] == ["opencode", 2]


def test_child_removed_during_claim_does_not_prevent_attempt_or_closure(
    loop_fixture: LoopFixture,
) -> None:
    loop_fixture.state["claim_remove_child"] = True
    loop_fixture.save_state()

    result, _ = loop_fixture.run_loop()

    state = loop_fixture.load_state()
    assert result.returncode == 0, result.stderr.decode()
    assert state["tickets"]["2"]["assignees"] == [{"login": "tester"}]
    assert state["tickets"]["2"]["state"] == "closed"
    assert [call["ticket"] for call in state["opencode_calls"]] == [2]
    assert [event[0] for event in state["events"]] == ["assign", "comment", "close"]


def test_ticket_closed_during_claim_is_rejected_by_final_live_check(
    loop_fixture: LoopFixture,
) -> None:
    loop_fixture.state["claim_close"] = True
    loop_fixture.save_state()

    result, _ = loop_fixture.run_loop()

    state = loop_fixture.load_state()
    assert result.returncode != 0
    assert b"no longer open and exclusively assigned" in result.stderr
    assert [call["ticket"] for call in state["opencode_calls"]] == [2]
    assert state["tickets"]["2"]["assignees"] == [{"login": "tester"}]
    assert [event[0] for event in state["events"]] == ["assign"]
    assert state["tickets"]["2"]["state"] == "closed"


def test_parent_closed_during_claim_does_not_veto_attempt_or_closure(
    loop_fixture: LoopFixture,
) -> None:
    loop_fixture.state["claim_close_parent"] = True
    loop_fixture.save_state()

    result, _ = loop_fixture.run_loop()

    state = loop_fixture.load_state()
    assert result.returncode == 0, result.stderr.decode()
    assert state["spec"]["state"] == "closed"
    assert state["tickets"]["2"]["state"] == "closed"
    assert [call["ticket"] for call in state["opencode_calls"]] == [2]
    assert [event[0] for event in state["events"]] == ["assign", "comment", "close"]


def test_ownership_change_after_harness_is_rejected(loop_fixture: LoopFixture) -> None:
    loop_fixture.state["agent_action"] = "change_owner"
    loop_fixture.save_state()
    existing_head = loop_fixture.git("rev-parse", "HEAD")

    result, _ = loop_fixture.run_loop("--max-iterations", "1")

    state = loop_fixture.load_state()
    assert result.returncode != 0
    assert b"no longer open and exclusively assigned" in result.stderr
    assert state["tickets"]["2"]["state"] == "open"
    assert state["tickets"]["2"]["assignees"] == [
        {"login": "tester"},
        {"login": "other"},
    ]
    assert state["report_observation"]["ticket_state"] == "open"
    assert state["report_observation"]["events"] == [["assign", 2, "tester"]]
    assert loop_fixture.git("rev-parse", "HEAD") != existing_head
    assert loop_fixture.git("status", "--porcelain") == ""
    assert [event[0] for event in state["events"]] == ["assign"]


@pytest.mark.parametrize(
    "action",
    ("add_blocker", "remove_child", "remove_ready_label"),
)
def test_selection_only_rules_changed_during_attempt_do_not_veto_closure(
    loop_fixture: LoopFixture,
    action: str,
) -> None:
    loop_fixture.state["agent_action"] = action
    loop_fixture.save_state()

    result, _ = loop_fixture.run_loop("--max-iterations", "1")

    state = loop_fixture.load_state()
    assert result.returncode == 0, result.stderr.decode()
    assert state["tickets"]["2"]["state"] == "closed"
    assert state["tickets"]["2"]["assignees"] == [{"login": "tester"}]
    assert [event[0] for event in state["events"]] == ["assign", "comment", "close"]
    if action == "add_blocker":
        assert state["tickets"]["2"]["issue_dependencies_summary"]["blocked_by"] == 1
    elif action == "remove_child":
        assert state["children"] == []
    else:
        assert state["tickets"]["2"]["labels"] == []


def test_parent_closed_during_attempt_does_not_veto_ticket_closure(
    loop_fixture: LoopFixture,
) -> None:
    loop_fixture.state["agent_action"] = "close_parent"
    loop_fixture.save_state()

    result, _ = loop_fixture.run_loop("--max-iterations", "1")

    state = loop_fixture.load_state()
    assert result.returncode == 0, result.stderr.decode()
    assert state["spec"]["state"] == "closed"
    assert state["tickets"]["2"]["state"] == "closed"
    assert [event[0] for event in state["events"]] == ["assign", "comment", "close"]


def test_ticket_closed_during_execution_is_not_closed_again_or_followed(
    loop_fixture: LoopFixture,
) -> None:
    loop_fixture.add_ticket(3)
    loop_fixture.state["agent_action"] = "close_ticket"
    loop_fixture.save_state()

    result, _ = loop_fixture.run_loop("--max-iterations", "2")

    state = loop_fixture.load_state()
    assert result.returncode != 0
    assert b"no longer open" in result.stderr
    assert [call["ticket"] for call in state["opencode_calls"]] == [2]
    assert state["tickets"]["2"]["state"] == "closed"
    assert state["tickets"]["3"]["state"] == "open"
    assert state["tickets"]["3"]["assignees"] == []
    assert [event[0] for event in state["events"]] == ["assign"]
    assert "implementation-2.txt" in loop_fixture.git("show", "--pretty=", "--name-only")


def test_github_close_failure_preserves_assignment_and_local_commit(
    loop_fixture: LoopFixture,
) -> None:
    loop_fixture.add_ticket(3)
    loop_fixture.state["close_failure"] = True
    loop_fixture.save_state()

    result, _ = loop_fixture.run_loop("--max-iterations", "2")

    state = loop_fixture.load_state()
    assert result.returncode != 0
    assert b"GitHub CLI failed during closing ticket" in result.stderr
    assert b"simulated GitHub closure failure" in result.stderr
    assert (
        b"The completion comment was posted, but closure of ticket #2 may have taken effect. "
        b"Inspect the live GitHub state before rerunning." in result.stderr
    )
    assert [call["ticket"] for call in state["opencode_calls"]] == [2]
    assert state["tickets"]["2"]["state"] == "open"
    assert state["tickets"]["2"]["assignees"] == [{"login": "tester"}]
    assert state["tickets"]["3"]["state"] == "open"
    assert state["tickets"]["3"]["assignees"] == []
    assert "implementation-2.txt" in loop_fixture.git("show", "--pretty=", "--name-only")
    assert [event[0] for event in state["events"]] == ["assign", "comment"]
    assert state["comments"]["2"][-1]["body"] == state["events"][-1][2]


@pytest.mark.parametrize(
    ("failure_setting", "expected_final_event", "diagnostic"),
    (
        (
            "close_comment_failure",
            "none",
            b"The completion comment for ticket #2 may have taken effect.",
        ),
        (
            "close_comment_failure_after_write",
            "comment",
            b"The completion comment for ticket #2 may have taken effect.",
        ),
        (
            "close_failure_after_write",
            "close",
            b"The completion comment was posted, but closure of ticket #2 may have taken effect.",
        ),
    ),
)
def test_partial_closure_outcomes_preserve_work_and_stop_before_the_next_ticket(
    loop_fixture: LoopFixture,
    failure_setting: str,
    expected_final_event: str,
    diagnostic: bytes,
) -> None:
    loop_fixture.add_ticket(3)
    loop_fixture.state[failure_setting] = True
    loop_fixture.state["close_failure_detail"] = (
        "simulated GitHub closure failure detail\nadditional closure stderr detail"
    )
    loop_fixture.save_state()

    result, runs = loop_fixture.run_loop("--max-iterations", "2")

    state = loop_fixture.load_state()
    attempt = runs[0] / "attempt-1-ticket-2"
    outcome = json.loads((attempt / "outcome.json").read_text())
    closure_comment = outcome["closure"]["comment"]
    assert result.returncode != 0
    assert (
        b"simulated GitHub closure failure detail\nadditional closure stderr detail"
        in result.stderr
    )
    assert diagnostic in result.stderr
    assert [call["ticket"] for call in state["opencode_calls"]] == [2]
    assert state["tickets"]["2"]["assignees"] == [{"login": "tester"}]
    assert state["tickets"]["3"]["state"] == "open"
    assert state["tickets"]["3"]["assignees"] == []
    assert "implementation-2.txt" in loop_fixture.git("show", "--pretty=", "--name-only")
    expected_events = ["assign"]
    if expected_final_event in {"comment", "close"}:
        expected_events.append("comment")
    if expected_final_event == "close":
        expected_events.append("close")
    assert [event[0] for event in state["events"]] == expected_events
    if expected_final_event == "none":
        assert state["tickets"]["2"]["state"] == "open"
        assert state["comments"]["2"][-1]["body"] != closure_comment
    elif expected_final_event == "comment":
        assert state["tickets"]["2"]["state"] == "open"
        assert state["comments"]["2"][-1]["body"] == closure_comment
    else:
        assert state["tickets"]["2"]["state"] == "closed"
    assert outcome["checks"]["report_evidence_valid"]
    if expected_final_event in {"none", "comment"}:
        assert outcome["closure"]["status"] == "not_attempted"
        assert outcome["closure"]["comment_status"] == "uncertain"
    else:
        assert outcome["closure"]["status"] == "uncertain"
        assert outcome["closure"]["comment_status"] == "confirmed"


def test_oversized_context_fails_before_claim_without_truncation(loop_fixture: LoopFixture) -> None:
    loop_fixture.state["tickets"]["2"]["body"] = "x" * 101_000
    loop_fixture.save_state()

    result, _ = loop_fixture.run_loop()

    state = loop_fixture.load_state()
    assert result.returncode != 0
    assert b"safe 100 KB command-line budget" in result.stderr
    assert state["tickets"]["2"]["assignees"] == []
    assert state["events"] == []
    assert state["opencode_calls"] == []
