"""Orchestrate a safe, sequential OpenCode-backed ticket lifecycle."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import stat
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

from .config import Options
from .errors import DiagnosticContext, LoopError
from .git import (
    RepositoryLock,
    assert_checkout,
    current_head,
    discover_checkout,
    require_unchanged_or_descendant,
)
from .github import GitHub, JsonObject, Repository
from .harness import ProcessOutcome, run_opencode, select_opencode
from .records import RETENTION_DAYS, RunRecords
from .reporting import is_acceptable_blocked_reason, unique_json_object

_MAX_PROMPT_BYTES = 100_000


def _require_command(name: str) -> None:
    if shutil.which(name) is None:
        raise LoopError(
            f"Required executable {name!r} was not found on PATH. "
            f"Manually install {name!r} or add it to PATH, then retry."
        )


def _write_private_file(path: Path, contents: bytes, mode: int) -> None:
    descriptor: int | None = None
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        with os.fdopen(descriptor, "wb") as output:
            descriptor = None
            output.write(contents)
    except OSError as error:
        raise LoopError(
            f"Cannot create private per-attempt reporting file {path}: {error}"
        ) from error
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _new_report_command(
    target_root: Path,
    ticket_number: int,
    attempt_id: str,
    result_path: Path,
) -> tuple[Path, Path]:
    try:
        directory = Path(tempfile.mkdtemp(prefix="implement-loop-report-")).resolve()
    except OSError as error:
        raise LoopError(f"Cannot create a private temporary result directory: {error}") from error
    if directory.is_relative_to(target_root.resolve()):
        try:
            shutil.rmtree(directory)
        except OSError:
            pass
        raise LoopError(
            "The system temporary directory is inside the target checkout; "
            "choose an external temporary directory before running."
        )
    try:
        directory.chmod(0o700)
    except OSError as error:
        try:
            shutil.rmtree(directory)
        except OSError:
            pass
        raise LoopError(f"Cannot make the temporary result directory private: {error}") from error
    if result_path.is_relative_to(target_root.resolve()):
        try:
            shutil.rmtree(directory)
        except OSError:
            pass
        raise LoopError("The per-attempt report destination must be outside the target checkout.")
    if os.path.lexists(result_path):
        try:
            shutil.rmtree(directory)
        except OSError:
            pass
        raise LoopError(
            "The unique completion-result destination already exists; refusing to reuse it."
        )
    context_path = directory / "report-context.json"
    report_command = directory / "implement-loop-report"
    context = {
        "issue": ticket_number,
        "attempt_id": attempt_id,
        "result_path": str(result_path),
    }
    source_module = Path(__file__).with_name("reporting.py").resolve()
    command = (
        "#!/bin/sh\n"
        f"IMPLEMENT_LOOP_REPORT_CONTEXT={shlex.quote(str(context_path))} \\\n"
        f'exec {shlex.quote(sys.executable)} {shlex.quote(str(source_module))} "$@"\n'
    )
    try:
        _write_private_file(
            context_path,
            (json.dumps(context, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode(),
            0o600,
        )
        _write_private_file(report_command, command.encode(), 0o700)
    except LoopError:
        try:
            shutil.rmtree(directory)
        except OSError:
            pass
        raise
    return directory, report_command


def _build_prompt(
    *,
    repository: Repository,
    branch: str,
    spec_number: int,
    ticket_number: int,
    report_command: Path,
    context: dict[str, Any],
    skill_reference: str,
) -> str:
    requirements = json.dumps(context, ensure_ascii=False, indent=2)
    return (
        f"{skill_reference} Implement only ticket #{ticket_number} in {repository.repo_ref} "
        f"on the current branch {branch}. Use parent spec #{spec_number} and the issue "
        "discussion as requirements context for this ticket.\n\n"
        "Follow the implement skill and the repository’s guidance for implementation, "
        "review, and validation. Apply the same scope to any delegated work, and finish "
        "and incorporate that work before reporting.\n\n"
        "Keep the work local and preserve existing history. The Loop handles GitHub "
        "issue updates; the operator handles pushing and pull requests.\n\n"
        f"Completion report command: {shlex.quote(str(report_command))}\n\n"
        "When the ticket meets its acceptance criteria, required review is complete, "
        "and required validation passes, commit any new implementation changes locally. "
        "Already-committed work needs no additional or empty commit. Leave the checkout "
        "clean. Then report:\n"
        f"{shlex.quote(str(report_command))} completed --acceptance-criteria passed "
        "--validation passed\n\n"
        "If you can’t complete the ticket or a required check doesn’t pass, "
        "report what’s blocking you:\n"
        f"{shlex.quote(str(report_command))} blocked --reason 'Describe the blocker'\n\n"
        "Choose one outcome and confirm the command succeeds. If you lose this prompt, "
        'run "$IMPLEMENT_LOOP_REPORT_COMMAND" --help to recover the reporting instructions.\n\n'
        "Requirements data follows as JSON:\n"
        f"{requirements}\n"
    )


def _assert_ticket_claim(
    ticket: JsonObject,
    ticket_number: int,
    login: str,
) -> None:
    assignees = ticket["assignees"]
    if ticket.get("state") != "open" or len(assignees) != 1 or assignees[0]["login"] != login:
        raise LoopError(
            f"Ticket #{ticket_number} is no longer open and exclusively assigned to {login}."
        )


def _select_ticket(
    github: GitHub,
    repository: Repository,
    spec_number: int,
    repository_url: str,
) -> tuple[JsonObject, JsonObject | None, dict[str, int]]:
    spec = github.get_spec(repository, spec_number)
    if spec.get("repository_url") != repository_url:
        raise LoopError(f"Spec #{spec_number} changed repository metadata during the run.")
    if spec.get("state") not in ("open", "closed"):
        raise LoopError(f"Spec #{spec_number} is missing a valid issue state.")
    if spec["state"] == "closed":
        return (
            spec,
            None,
            {"open": 0, "blocked": 0, "assigned": 0, "missing_label": 0},
        )
    children = github.get_children(repository, spec_number, repository_url)
    open_count = 0
    blocked_count = 0
    assigned_count = 0
    missing_label_count = 0

    for child in children:
        if child["state"] != "open":
            continue
        ticket_number = child["number"]
        ticket = github.get_ticket(repository, ticket_number, repository_url)
        if ticket["state"] != "open":
            continue
        open_count += 1
        blocked_by, labels = github.ticket_selection_metadata(ticket, ticket_number)
        if blocked_by > 0:
            blocked_count += 1
            continue
        if ticket["assignees"]:
            assigned_count += 1
            continue
        if "ready-for-agent" not in labels:
            missing_label_count += 1
            continue
        return (
            spec,
            ticket,
            {
                "open": open_count,
                "blocked": blocked_count,
                "assigned": assigned_count,
                "missing_label": missing_label_count,
            },
        )

    return (
        spec,
        None,
        {
            "open": open_count,
            "blocked": blocked_count,
            "assigned": assigned_count,
            "missing_label": missing_label_count,
        },
    )


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant {value!r}")


def _record_result(
    result_path: Path,
    ticket_number: int,
    attempt_id: str,
) -> tuple[JsonObject | None, str | None, dict[str, Any]]:
    if not os.path.lexists(result_path):
        return _reject_result(
            "missing",
            "OpenCode did not submit a required per-attempt completion report.",
        )

    try:
        details = result_path.lstat()
    except OSError as error:
        return _reject_result(
            "unreadable",
            "The per-attempt result file could not be read.",
            {"cause": str(error)},
        )
    if not stat.S_ISREG(details.st_mode):
        return _reject_result(
            "wrong_file_type",
            "The per-attempt result destination is not a regular file.",
        )

    try:
        raw_result = result_path.read_bytes()
    except OSError as error:
        return _reject_result(
            "unreadable",
            "The per-attempt result file could not be read.",
            {"cause": str(error)},
        )
    try:
        parsed = json.loads(
            raw_result.decode("utf-8"),
            object_pairs_hook=unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except UnicodeDecodeError, json.JSONDecodeError, ValueError:
        return _reject_result(
            "malformed_json",
            "The per-attempt result file is not valid UTF-8 JSON or contains ambiguous fields.",
        )
    if not isinstance(parsed, dict):
        return _reject_result(
            "wrong_json_type",
            "The per-attempt result must be a JSON object.",
        )

    validation_error: str | None
    if parsed.get("status") == "conflict":
        validation_error = _validate_conflict(parsed, ticket_number, attempt_id)
    else:
        validation_error = _validate_report(parsed, ticket_number, attempt_id)
        if validation_error is None and parsed["status"] == "completed":
            if parsed["acceptance_criteria"] != "passed":
                validation_error = (
                    "The per-attempt result does not report passed acceptance criteria."
                )
            elif parsed["validation"] != "passed":
                validation_error = "The per-attempt result does not report passed validation."

    if validation_error is not None:
        status = "conflict" if parsed.get("status") == "conflict" else "rejected"
        error_details: dict[str, Any] = {"error": validation_error}
        if status == "conflict":
            error_details["reports"] = parsed.get("reports")
        elif parsed.get("status") == "blocked" and "reason" in parsed:
            error_details["reason"] = parsed["reason"]
        return _reject_result(
            status,
            validation_error,
            error_details,
        )
    if parsed["status"] == "blocked":
        reason = parsed["reason"]
        return (
            parsed,
            f"Ticket #{ticket_number} was reported blocked: {reason}",
            {"status": "blocked", "reason": reason},
        )

    return parsed, None, {"status": "valid"}


def _validate_report(report: Any, ticket_number: int, attempt_id: str) -> str | None:
    if not isinstance(report, dict):
        return "A persisted report is malformed or ambiguous."
    identity_error = _validate_report_identity(report, ticket_number, attempt_id)
    if identity_error is not None:
        return identity_error

    if report.get("status") == "completed":
        if set(report) != {
            "issue",
            "attempt_id",
            "status",
            "acceptance_criteria",
            "validation",
        }:
            return "The per-attempt result is malformed or has ambiguous fields."
        if report.get("acceptance_criteria") not in {"passed", "failed"}:
            return "The per-attempt result has an invalid acceptance-criteria claim."
        if report.get("validation") not in {"passed", "failed"}:
            return "The per-attempt result has an invalid validation claim."
        return None

    if report.get("status") == "blocked":
        if set(report) != {"issue", "attempt_id", "status", "reason"}:
            return "The blocked report is malformed or has ambiguous fields."
        reason = report.get("reason")
        if not is_acceptable_blocked_reason(reason):
            return "The blocked report must include at least five non-whitespace reason characters."
        return None

    return "The per-attempt result does not report a supported completed or blocked outcome."


def _validate_report_identity(
    report: dict[str, Any], ticket_number: int, attempt_id: str
) -> str | None:
    if type(report.get("issue")) is not int or report["issue"] != ticket_number:
        return "A persisted report identifies the wrong ticket or has a wrong-type issue number."
    if not isinstance(report.get("attempt_id"), str) or report["attempt_id"] != attempt_id:
        return "A persisted report is stale or identifies the wrong attempt."
    return None


def _validate_conflict(parsed: dict[str, Any], ticket_number: int, attempt_id: str) -> str:
    identity_error = _validate_report_identity(parsed, ticket_number, attempt_id)
    if identity_error is not None:
        return identity_error
    if set(parsed) != {"status", "issue", "attempt_id", "reports"}:
        return "The persisted completion report is malformed or ambiguous."
    reports = parsed.get("reports")
    if not isinstance(reports, list) or len(reports) != 2:
        return "The persisted completion report is malformed or ambiguous."
    first_error = _validate_report(reports[0], ticket_number, attempt_id)
    second_error = _validate_report(reports[1], ticket_number, attempt_id)
    if first_error is not None or second_error is not None or reports[0] == reports[1]:
        return "The persisted completion report is malformed or ambiguous."
    message = "The persisted completion report contains conflicting completion reports."
    blocked_reasons = [report["reason"] for report in reports if report["status"] == "blocked"]
    if blocked_reasons:
        message += " Blocked reason(s): " + "; ".join(blocked_reasons)
    return message


def _reject_result(
    status: str,
    message: str,
    details: dict[str, Any] | None = None,
) -> tuple[None, str, dict[str, Any]]:
    summary: dict[str, Any] = {"status": status, "error": message}
    if details:
        summary.update({key: value for key, value in details.items() if key != "reports"})
    return None, message, summary


def _process_failure(outcome: ProcessOutcome) -> list[str]:
    failures: list[str] = []
    if outcome.spawn_error is not None:
        failures.append(outcome.spawn_error)
    elif outcome.exit_code != 0:
        failures.append(f"OpenCode exited with status {outcome.exit_code}.")
    if not outcome.log_persisted:
        failures.append(
            "Unable to persist the complete OpenCode output log"
            + (f": {outcome.log_error}." if outcome.log_error else ".")
        )
    return failures


def _closure_comment(
    branch: str,
    commit: str,
    before_commit: str,
    ticket_number: int,
    login: str,
) -> str:
    commit_status = (
        f"The Attempt created no new commit; HEAD remained at {commit}."
        if before_commit == commit
        else f"HEAD advanced to descendant commit {commit} from {before_commit}."
    )
    return (
        f"Implemented locally by implement-loop on branch {branch} at commit {commit}. "
        "The agent attested that acceptance criteria and required validation passed. "
        "The wrapper verified successful OpenCode exit, "
        "persisted raw output and a compact Attempt outcome, a valid Agent report, "
        "the original branch, a clean checkout, and that HEAD was unchanged or a descendant "
        f"of the starting commit {before_commit}. {commit_status} "
        f"Before closure, ticket #{ticket_number} was confirmed open and exclusively assigned "
        f"to {login}. The wrapper did not push or open a PR."
    )


def _write_attempt_context(
    records: RunRecords,
    attempt_dir: Path,
    spec: JsonObject,
    ticket: JsonObject,
    spec_comments: list[JsonObject],
    ticket_comments: list[JsonObject],
) -> dict[str, Any]:
    context = {
        "spec": spec,
        "ticket": ticket,
        "spec_comments": spec_comments,
        "ticket_comments": ticket_comments,
    }
    records.write_json(attempt_dir / "context.json", context, exclusive=True)
    return context


def run(options: Options, diagnostics: DiagnosticContext) -> None:
    """Run up to the configured number of sequential OpenCode-backed attempts."""

    os.umask(0o077)
    _require_command("git")
    _require_command("gh")
    harness = select_opencode(options.opencode)
    _require_command(harness.executable)
    checkout = discover_checkout(Path.cwd())
    lock = RepositoryLock(checkout.common_dir)
    lock.acquire()
    records: RunRecords | None = None
    try:
        assert_checkout(checkout)

        def remember_run_directory(path: Path) -> None:
            diagnostics.run_records = path

        records = RunRecords.create(
            checkout.root,
            options.records,
            on_run_directory_created=remember_run_directory,
        )
        run_metadata: dict[str, Any] = {
            "branch": checkout.branch,
            "initial_head": checkout.initial_head,
            "spec": options.spec_number,
            "max_iterations": options.max_iterations,
            "configuration_file": (
                str(options.config_file) if options.config_file is not None else None
            ),
            "records_directory": str(records.records_dir),
            "retention_days": RETENTION_DAYS,
            **harness.metadata(),
            "started_at": records.started_at.isoformat(),
        }
        records.write_json(records.run_dir / "run.json", run_metadata, exclusive=True)

        github = GitHub(checkout.root)
        repository = github.resolve_repository()
        login = github.authenticated_login(repository)
        spec = github.get_spec(repository, options.spec_number)
        repository_url = spec.get("repository_url")
        if not isinstance(repository_url, str) or not repository_url:
            raise LoopError(f"Spec #{options.spec_number} is missing repository metadata.")

        run_metadata.update(
            repository=repository.repo_ref,
            github_host=repository.host,
            login=login,
        )
        records.write_json(records.run_dir / "run.json", run_metadata)
        print(
            f"Spec #{options.spec_number} | {repository.repo_ref} | branch "
            f"{checkout.branch} | max {options.max_iterations} attempts"
        )
        print(f"{harness.display_name}: {harness.model_summary} | records: {records.run_dir}")

        attempts = 0
        completed = 0
        while True:
            assert_checkout(checkout)
            spec, ticket, counts = _select_ticket(
                github,
                repository,
                options.spec_number,
                repository_url,
            )
            if ticket is None:
                print(
                    "No eligible children with the required 'ready-for-agent' label: "
                    f"{counts['open']} open candidates; {counts['blocked']} blocked; "
                    f"{counts['assigned']} otherwise assigned; "
                    f"{counts['missing_label']} missing the required label. "
                    f"Completed {completed} ticket(s)."
                )
                return
            if attempts >= options.max_iterations:
                print(
                    f"Attempt limit reached after {attempts} invocation(s); "
                    f"completed {completed} ticket(s)."
                )
                return

            ticket_number = ticket["number"]
            diagnostics.ticket_number = ticket_number
            diagnostics.ticket_records = None
            diagnostics.harness_invoked = False
            attempt_number = attempts + 1
            attempt_id = str(uuid.uuid4())
            attempt_dir = records.attempt_directory(attempt_number, ticket_number)
            diagnostics.ticket_records = attempt_dir
            result_path = attempt_dir / "completion-result.json"
            result_directory, report_command = _new_report_command(
                checkout.root,
                ticket_number,
                attempt_id,
                result_path,
            )
            attempt_outcome_path = attempt_dir / "outcome.json"
            attempt_outcome: dict[str, Any] | None = None
            checks_started = False
            comment_started = False
            close_started = False
            try:
                spec_comments = github.get_comments(repository, options.spec_number)
                ticket_comments = github.get_comments(repository, ticket_number)
                context = _write_attempt_context(
                    records,
                    attempt_dir,
                    spec,
                    ticket,
                    spec_comments,
                    ticket_comments,
                )
                prompt = _build_prompt(
                    repository=repository,
                    branch=checkout.branch,
                    spec_number=options.spec_number,
                    ticket_number=ticket_number,
                    report_command=report_command,
                    context=context,
                    skill_reference=harness.skill_reference,
                )
                if len(prompt.encode("utf-8")) > _MAX_PROMPT_BYTES:
                    raise LoopError(
                        "The prompt exceeds the safe 100 KB command-line budget. "
                        "Reduce issue or comment size before running."
                    )
                if os.path.lexists(result_path):
                    raise LoopError(
                        "The unique completion-result destination already exists; "
                        "refusing to invoke OpenCode."
                    )
                records.write_text(attempt_dir / "prompt.txt", prompt, exclusive=True)
                records.write_json(
                    attempt_dir / "attempt.json",
                    {
                        "issue": ticket_number,
                        "attempt": attempt_number,
                        "attempt_id": attempt_id,
                        "result_path": str(result_path),
                        **harness.metadata(),
                    },
                    exclusive=True,
                )

                assert_checkout(checkout)
                github.assign(repository, ticket_number, login)
                assert_checkout(checkout)
                before_head = current_head(checkout)

                print(
                    f"\n=== Attempt {attempt_number}/{options.max_iterations}: "
                    f"ticket #{ticket_number} ===",
                    flush=True,
                )
                attempts += 1

                attempt_outcome = {
                    "status": "running",
                    "process": {"status": "not_finished"},
                    "report": {"status": "not_evaluated"},
                    "checks": {"claim_confirmed": True},
                    "commit": None,
                    "closure": {"status": "not_attempted"},
                }
                records.write_json(attempt_outcome_path, attempt_outcome, exclusive=True)

                def mark_harness_invocation_starting() -> None:
                    diagnostics.harness_invoked = True

                process_outcome = run_opencode(
                    harness,
                    prompt,
                    checkout.root,
                    attempt_dir / "agent.log",
                    report_command,
                    on_invocation_starting=mark_harness_invocation_starting,
                )
                if process_outcome.spawn_error is not None:
                    diagnostics.harness_invoked = False
                attempt_outcome["process"] = process_outcome.as_json()
                result, result_error, report_summary = _record_result(
                    result_path,
                    ticket_number,
                    attempt_id,
                )
                attempt_outcome["report"] = report_summary
                process_failures = _process_failure(process_outcome)
                failures = list(process_failures)
                if result_error is not None:
                    failures.append(result_error)
                if failures:
                    diagnostic = " ".join(failures) + f" Ticket #{ticket_number} stays open."
                    attempt_outcome["status"] = (
                        "blocked"
                        if result is not None
                        and result["status"] == "blocked"
                        and not process_failures
                        else "failed"
                    )
                    records.write_json(attempt_outcome_path, attempt_outcome)
                    raise LoopError(diagnostic)
                if result is None:
                    diagnostic = (
                        f"No valid result evidence for ticket #{ticket_number}; it stays open."
                    )
                    attempt_outcome["status"] = "failed"
                    attempt_outcome["diagnostic"] = diagnostic
                    records.write_json(attempt_outcome_path, attempt_outcome)
                    raise LoopError(diagnostic)

                records.write_json(attempt_outcome_path, attempt_outcome)

                checks_started = True
                assert_checkout(checkout)
                after_head = current_head(checkout)
                require_unchanged_or_descendant(checkout, before_head, after_head)
                final_ticket = github.get_ticket(
                    repository,
                    ticket_number,
                    repository_url,
                    validate_body=False,
                )
                _assert_ticket_claim(final_ticket, ticket_number, login)
                closure_comment = _closure_comment(
                    checkout.branch,
                    after_head,
                    before_head,
                    ticket_number,
                    login,
                )
                attempt_outcome["checks"].update(
                    {
                        "records_persisted": True,
                        "report_evidence_valid": True,
                        "branch_unchanged": True,
                        "checkout_clean": True,
                        "head_unchanged_or_descendant": True,
                        "ticket_open_exclusively_assigned": True,
                    }
                )
                attempt_outcome["commit"] = {"before": before_head, "after": after_head}
                attempt_outcome["closure"] = {
                    "status": "pending",
                    "comment_status": "pending",
                    "comment": closure_comment,
                }
                records.write_json(attempt_outcome_path, attempt_outcome)

                comment_started = True
                github.post_comment(repository, ticket_number, closure_comment)
                attempt_outcome["closure"]["comment_status"] = "confirmed"
                records.write_json(attempt_outcome_path, attempt_outcome)

                close_started = True
                github.close(repository, ticket_number)
                attempt_outcome["status"] = "completed"
                attempt_outcome["checks"]["ticket_closed"] = True
                attempt_outcome["closure"]["status"] = "confirmed"
                records.write_json(attempt_outcome_path, attempt_outcome)
                completed += 1
                print(f"Completed ticket #{ticket_number} at {after_head}.")
            except KeyboardInterrupt:
                if attempt_outcome is not None and attempt_outcome["status"] == "running":
                    if attempt_outcome["process"].get("status") == "not_finished":
                        attempt_outcome["process"] = {
                            "status": "interrupted",
                            "exit_code": None,
                        }
                    attempt_outcome["status"] = "interrupted"
                    if checks_started:
                        attempt_outcome["checks"].update(status="interrupted")
                    else:
                        attempt_outcome["diagnostic"] = (
                            "The harness or wrapper was interrupted before the Attempt completed."
                        )
                    if attempt_outcome["closure"]["status"] == "pending":
                        if (
                            comment_started
                            and attempt_outcome["closure"].get("comment_status") == "pending"
                        ):
                            attempt_outcome["closure"]["comment_status"] = "uncertain"
                        attempt_outcome["closure"]["status"] = (
                            "uncertain" if close_started else "not_attempted"
                        )
                    records.write_json(attempt_outcome_path, attempt_outcome)
                raise
            except (LoopError, OSError) as error:
                if attempt_outcome is not None and attempt_outcome["status"] == "running":
                    attempt_outcome["status"] = "failed"
                    if checks_started:
                        attempt_outcome["checks"].update(
                            status="failed",
                            diagnostic=str(error),
                        )
                    else:
                        attempt_outcome["diagnostic"] = str(error)
                    if attempt_outcome["closure"]["status"] == "pending":
                        if (
                            comment_started
                            and attempt_outcome["closure"].get("comment_status") == "pending"
                        ):
                            attempt_outcome["closure"]["comment_status"] = "uncertain"
                        attempt_outcome["closure"]["status"] = (
                            "uncertain" if close_started else "not_attempted"
                        )
                    records.write_json(attempt_outcome_path, attempt_outcome)
                raise
            finally:
                try:
                    shutil.rmtree(result_directory)
                except OSError as error:
                    print(
                        f"Warning: cannot remove temporary result directory "
                        f"{result_directory}: {error}",
                        file=sys.stderr,
                    )
            diagnostics.clear_ticket()
    except KeyboardInterrupt, LoopError, OSError:
        diagnostics.handled_failure = True
        raise
    finally:
        if records is not None:
            records.finish()
            if not diagnostics.handled_failure:
                print(f"Run records: {records.run_dir}", file=sys.stderr)
        lock.release()
