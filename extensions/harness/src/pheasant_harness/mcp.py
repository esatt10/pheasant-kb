"""MCP adapter: the same service functions the HTTP routes call."""

from __future__ import annotations

from typing import Any, Literal

from pheasant_harness import service
from pheasant_harness.models import (
    ApprovalRequest,
    ConnectionPolicyRequest,
    DiscoverRequest,
    GrepRequest,
    ReadRequest,
    RegisterRequest,
    ResumeRequest,
    RunRequest,
    StartRequest,
)


def register_harness_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    services = tools.services

    @mcp.tool()
    @anticipated
    def harness_contract(knowledge_base: str) -> dict:
        """What this agentic runtime supports: tools, workloads and their definitions of done,
        delivery adapters and what each can promise, resolvers, sandbox isolation and run states."""
        return service.contract(services, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_register(knowledge_base: str, request: RegisterRequest) -> dict:
        """Register a place to look: file:// (a folder or git checkout under the region's allowed
        roots) or pheasant://<source>/<prefix>. Records a pointer only; reading it needs a grant."""
        return service.register(services, request, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_list_registrations(knowledge_base: str) -> dict:
        """List registrations and whether you may read each."""
        return service.registrations(services, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_resolve(
        knowledge_base: str, registration_id: str, version_selector: str | None = None
    ) -> dict:
        """Pin a registration to a revision (commit, snapshot or manifest digest) you can cite."""
        return service.resolve(services, registration_id, version_selector, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_set_grant(
        knowledge_base: str, registration_id: str, principal: str, granted: bool = True
    ) -> dict:
        """Grant or revoke one principal's access to a registration. Revocation applies to resumes,
        caches and deliveries of runs already in flight."""
        return service.set_grant(services, registration_id, principal, granted, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_enumerate(
        knowledge_base: str,
        registration_id: str,
        revision: str | None = None,
        prefix: str = "",
        cursor: str | None = None,
        limit: int = 200,
    ) -> dict:
        """List a revision's entries with kind, digest, hidden/ignored/binary/generated flags."""
        return service.enumerate_entries(
            services, registration_id, revision, prefix, cursor, limit, knowledge_base
        )

    @mcp.tool()
    @anticipated
    def harness_grep(knowledge_base: str, request: GrepRequest) -> dict:
        """Literal or regex search over a pinned revision.

        The coverage block says what was scanned and skipped; only a complete
        scan supports a count or absence. Pass next_cursor to resume.
        """
        return service.grep(services, request, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_read(knowledge_base: str, request: ReadRequest) -> dict:
        """Read a line range of one entry at a pinned revision, with a citable locator."""
        return service.read(services, request, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_discover(knowledge_base: str, request: DiscoverRequest) -> dict:
        """Candidate locations from the region's search index, with index version and the digest it
        indexed. Candidates are places to look; open the source before citing it."""
        return service.discover(services, request, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_start_run(
        knowledge_base: str,
        request: RunRequest,
        client_key: str,
        source_names: list[str] | None = None,
    ) -> dict:
        """Start a durable, verified run (answer, summarize, build_content, code_change). The same
        client_key with the same request returns the same run; with a different
        request it is refused.
        A run reads only its inputs: registration ids in request.inputs, and the indexed
        sources named in source_names (each registered for you as pheasant://<source> if it
        is not yet). With neither, discovery can point at places but nothing can be cited.
        Follow it with harness_run_events (after_seq) or harness_run_status."""
        return service.start_run(
            services,
            StartRequest(request=request, client_key=client_key, source_names=source_names or []),
            knowledge_base,
        )

    @mcp.tool()
    @anticipated
    def harness_list_runs(knowledge_base: str, limit: int = 50) -> dict:
        """Your runs, newest first."""
        return service.list_runs(services, limit, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_run_status(knowledge_base: str, run_id: str) -> dict:
        """A run's state, budget spent and remaining, effects and its final handoff."""
        return service.run_status(services, run_id, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_run_events(
        knowledge_base: str, run_id: str, after_seq: int = 0, limit: int = 200
    ) -> dict:
        """Journal events after a sequence number: gap-free, so a reader misses nothing."""
        return service.run_events(services, run_id, after_seq, limit, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_wait_run(
        knowledge_base: str, run_id: str, after_seq: int = 0, timeout: float = 25.0
    ) -> dict:
        """Wait (up to 55 s a call) until the run writes past after_seq or ends, instead of
        polling: returns the new events and the run's status, or timed_out true when nothing
        changed (call again with the same after_seq, which is next_after_seq of the last
        answer)."""
        return service.wait_run(services, run_id, after_seq, timeout, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_run_outputs(knowledge_base: str, run_id: str) -> dict:
        """What a run made and where it went: each deliverable's destination (an artifact in
        the artifacts source, a file, a commit), its full folder path, and its files as a tree
        with sizes. A verified result not delivered yet is listed as a draft (saved false)."""
        return service.run_outputs(services, run_id, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_get_run_detail(knowledge_base: str, run_id: str) -> dict:
        """Steps, attempts, fences, evidence, artifacts, checks, sandboxes and integrity."""
        return service.run_detail(services, run_id, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_step_run(knowledge_base: str, run_id: str) -> dict:
        """Advance a run now on this replica (a background runner also advances it)."""
        return service.advance_run(services, run_id, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_resume_run(knowledge_base: str, run_id: str, input: dict | None = None) -> dict:
        """Resume a waiting run with the input it asked for. Authority is checked again first."""
        return service.resume_run(
            services, run_id, ResumeRequest(input=input or {}), knowledge_base
        )

    @mcp.tool()
    @anticipated
    def harness_cancel_run(knowledge_base: str, run_id: str) -> dict:
        """Cancel durably: no new effects are scheduled, running sandboxes are stopped, and effects
        already committed or still uncertain are reported."""
        return service.cancel_run(services, run_id, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_get_artifact(knowledge_base: str, run_id: str, digest: str) -> dict:
        """One artifact of a run by digest: a document, render, figure or code tree."""
        return service.artifact(services, run_id, digest, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_resolve_effect(
        knowledge_base: str,
        run_id: str,
        operation_id: str,
        disposition: Literal["applied", "not_applied"],
    ) -> dict:
        """Record an operator's finding about an uncertain external effect, so the run can finish
        without blindly repeating a write the target cannot deduplicate."""
        return service.resolve_effect(services, run_id, operation_id, disposition, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_decide_approval(
        knowledge_base: str,
        run_id: str,
        operation_id: str,
        decision: Literal["approve", "reject"],
        note: str = "",
    ) -> dict:
        """Approve or reject the one write a waiting run would make through a connection.
        Approving is an operator's decision and never the requester's own unless the
        connection's policy allows self-approval; an approval cannot widen the policy."""
        return service.decide_approval(
            services,
            run_id,
            operation_id,
            ApprovalRequest(decision=decision, note=note),
            knowledge_base,
        )

    @mcp.tool()
    @anticipated
    def harness_usable_connections(knowledge_base: str) -> dict:
        """Connections a run may work through now: what each allows and the repositories,
        folders or drives its policy names. Pick one to browse or register as an input."""
        return service.usable_connections(services, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_browse_connection(
        knowledge_base: str,
        connection: str,
        location: str = "",
        path: str = "",
        ref: str | None = None,
    ) -> dict:
        """Browse through a connection under its policy: a GitHub repository's branches and
        one directory (location owner/repo, path a folder, ref a branch), a Drive folder's
        children (location a folder id) or a OneDrive folder (location a drive id)."""
        return service.browse_connection(services, connection, location, path, ref, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_attach_files(
        knowledge_base: str,
        files: list[dict],
        label: str | None = None,
        sync: bool = True,
        keep_in_uploads: bool = True,
    ) -> dict:
        """Attach files to a run: [{name, content, encoding: utf-8|base64}]. Returns a
        registration id to pass as an input. Documents (PDF, Word, PowerPoint, Excel, RTF,
        EPUB) also get extracted text; the originals are kept in Pheasant's uploads source
        and synced, so they are searchable there too."""
        import base64 as _b64

        decoded = []
        for item in files:
            content = item.get("content") or ""
            if item.get("encoding") == "base64":
                decoded.append((str(item.get("name") or ""), _b64.b64decode(content)))
            else:
                decoded.append((str(item.get("name") or ""), str(content).encode("utf-8")))
        return service.attach_files(services, decoded, label, sync, keep_in_uploads, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_list_connections(knowledge_base: str) -> dict:
        """Connected accounts (never their secrets), what the harness could do through each,
        and the policy that says what it may: actions, resources, quotas, approval."""
        return service.connections(services, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_set_connection_policy(
        knowledge_base: str, connection: str, policy: ConnectionPolicyRequest
    ) -> dict:
        """Set what the harness may do through one connection. Until a policy exists the
        connection is unusable here; delete, share and similar actions can never be enabled."""
        return service.set_connection_policy(services, connection, policy, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_disable_connection_policy(knowledge_base: str, connection: str) -> dict:
        """Stop every harness use of a connection at its next request, in-flight runs included."""
        return service.disable_connection_policy(services, connection, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_connection_policy_history(knowledge_base: str, connection: str) -> dict:
        """Every version of a connection's harness policy, who set it and when."""
        return service.connection_policy_history(services, connection, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_connection_calls(
        knowledge_base: str,
        run_id: str | None = None,
        connection: str | None = None,
        limit: int = 200,
    ) -> dict:
        """The audit of requests made or refused through connections: action, resource,
        outcome, status and bytes, and why a denial was one. Never a credential."""
        return service.connection_calls(services, run_id, connection, limit, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_attachment_documents(knowledge_base: str, registration_id: str) -> dict:
        """The files of an attachment with the metadata the index gives each (type, MIME,
        what read it, the archive it came from) and the Pheasant document it became."""
        return service.attachment_documents(services, registration_id, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_telemetry(knowledge_base: str, window_hours: float = 168) -> dict:
        """Operator view: runs by state and workload, durations, spend, checks, deliveries,
        connection calls, approvals waiting, trace export status and every telemetry
        destination (Prometheus, stdout spans, OTLP, Azure Monitor) with its last test.
        ``cost`` is what runs' model calls cost, priced by the region's meter exactly as
        get_usage prices them: the harness channel's totals by model, each workload's and
        step action's share (planning separately), and each recent run's ``cost``. Money
        is an operator admin's (``cost_visible``); others get the calls and tokens."""
        return service.telemetry(services, window_hours, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_test_telemetry(knowledge_base: str, destination: str) -> dict:
        """Send one test span or metric to a telemetry destination (prometheus, stdout, otlp,
        azure_monitor) and report whether it arrived. Recorded with who ran it."""
        return service.test_telemetry(services, destination, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_run_trace(knowledge_base: str, run_id: str) -> dict:
        """One run's OpenTelemetry trace, span by span: phases, step attempts, connection
        calls, effects and checks. The trace id is the one exported."""
        return service.run_trace(services, run_id, knowledge_base)

    @mcp.tool()
    @anticipated
    def harness_reap_sandboxes(knowledge_base: str) -> dict:
        """Dispose of abandoned sandbox generations and report disposal times."""
        return service.reap(services, knowledge_base)
