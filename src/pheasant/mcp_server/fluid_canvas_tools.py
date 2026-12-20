"""Workspace MCP adapters for private canvas and bounded task metadata."""

from pheasant.mcp_server import kb_endpoints
from pheasant.mcp_server.descriptions import TOOLS
from pheasant.services import fluid, kb_scope
from pheasant.services.fluid_canvas import Canvas, Tasks


def register_fluid_canvas_tools(mcp, tools, anticipated):
    def call(cls, fn):
        endpoint = kb_endpoints.current()
        if endpoint is None or endpoint.kind != "workspace":
            raise ValueError("pilot tools require a workspace endpoint")
        with kb_scope.searching_across(endpoint.knowledge_bases):
            service, actor = fluid.builder_context(tools.services)
            return fn(cls(service, actor))

    @mcp.tool(description=TOOLS["list_pilot_boards"])
    @anticipated
    def list_pilot_boards():
        """List private authorized boards."""
        return call(Canvas, lambda c: c.list_boards())

    @mcp.tool(description=TOOLS["create_pilot_board"])
    @anticipated
    def create_pilot_board(board_id: str):
        """Create a private board."""
        return call(Canvas, lambda c: c.create_board(board_id))

    @mcp.tool(description=TOOLS["get_pilot_board"])
    @anticipated
    def get_pilot_board(board_id: str):
        """Read the current authorized board revision."""
        return call(Canvas, lambda c: c.get_board(board_id))

    @mcp.tool(description=TOOLS["operate_pilot_board"])
    @anticipated
    def operate_pilot_board(board_id: str, expected_revision: int, operation_id: str, action: dict):
        """Apply or replay an actor-owned board operation."""
        return call(Canvas, lambda c: c.operate(board_id, expected_revision, operation_id, action))

    @mcp.tool(description=TOOLS["create_pilot_task"])
    @anticipated
    def create_pilot_task(
        task_id: str,
        composition_id: str | None = None,
        ttl_seconds: int = 120,
        composition_ids: list[str] | None = None,
        knowledge_bases: list[str] | None = None,
    ):
        """Freeze an authorized composition for a short task."""
        return call(
            Tasks,
            lambda t: t.create(
                task_id, composition_id, ttl_seconds, composition_ids, knowledge_bases
            ),
        )

    @mcp.tool(description=TOOLS["get_pilot_task"])
    @anticipated
    def get_pilot_task(task_id: str):
        """Read a live task after reauthorizing its frozen snapshot."""
        return call(Tasks, lambda t: t.get(task_id))

    @mcp.tool(description=TOOLS["extend_pilot_task"])
    @anticipated
    def extend_pilot_task(
        task_id: str,
        expected_generation: int,
        ttl_seconds: int = 120,
        add_composition_ids: list[str] | None = None,
        add_knowledge_bases: list[str] | None = None,
    ):
        """Extend a live task and advance its generation."""
        return call(
            Tasks,
            lambda t: t.extend(
                task_id, expected_generation, ttl_seconds, add_composition_ids, add_knowledge_bases
            ),
        )

    @mcp.tool(description=TOOLS["end_pilot_task"])
    @anticipated
    def end_pilot_task(task_id: str, expected_generation: int):
        """End a task and close all task-bound reads."""
        return call(Tasks, lambda t: t.end(task_id, expected_generation))

    @mcp.tool(description=TOOLS["search_pilot_task"])
    @anticipated
    def search_pilot_task(
        task_id: str,
        expected_generation: int,
        query: str,
        limit: int = 10,
        idempotency_key: str | None = None,
    ):
        """Search the task's frozen eligible document revisions."""
        return call(
            Tasks, lambda t: t.search(task_id, expected_generation, query, limit, idempotency_key)
        )

    @mcp.tool(description=TOOLS["ask_pilot_task"])
    @anticipated
    def ask_pilot_task(
        task_id: str,
        expected_generation: int,
        question: str,
        limit: int = 3,
        idempotency_key: str | None = None,
    ):
        """Return extractive evidence from the task's frozen eligible revisions."""
        return call(
            Tasks, lambda t: t.ask(task_id, expected_generation, question, limit, idempotency_key)
        )

    @mcp.tool(description=TOOLS["preview_pilot_task_promotion"])
    @anticipated
    def preview_pilot_task_promotion(
        task_id: str, expected_generation: int, promotion_id: str, target_id: str
    ):
        """Review a private composition promotion of a live task."""
        return call(
            Tasks,
            lambda t: t.preview_promotion(task_id, expected_generation, promotion_id, target_id),
        )

    @mcp.tool(description=TOOLS["apply_pilot_task_promotion"])
    @anticipated
    def apply_pilot_task_promotion(
        task_id: str, expected_generation: int, promotion_id: str, preview_token: str
    ):
        """Apply an unchanged, explicitly previewed private composition promotion."""
        return call(
            Tasks,
            lambda t: t.apply_promotion(task_id, expected_generation, promotion_id, preview_token),
        )

    @mcp.tool(description=TOOLS["list_pilot_task_history"])
    @anticipated
    def list_pilot_task_history(task_id: str, generation: int, limit: int = 25):
        """List retained runs in a live task generation."""
        return call(Tasks, lambda t: t.list_history(task_id, generation, limit))

    @mcp.tool(description=TOOLS["get_pilot_task_history"])
    @anticipated
    def get_pilot_task_history(task_id: str, generation: int, run_id: str, replay: bool = False):
        """Read or replay retained evidence while its task generation remains live."""
        return call(Tasks, lambda t: t.history(task_id, generation, run_id, replay=replay))

    @mcp.tool(description=TOOLS["compare_pilot_task_history"])
    @anticipated
    def compare_pilot_task_history(
        task_id: str, generation: int, left_run_id: str, right_run_id: str
    ):
        """Compare retained runs in the same live task generation."""
        return call(
            Tasks, lambda t: t.compare_history(task_id, generation, left_run_id, right_run_id)
        )

    @mcp.tool(description=TOOLS["get_pilot_task_evidence"])
    @anticipated
    def get_pilot_task_evidence(task_id: str, generation: int, run_id: str):
        """Read task evidence only while the task and snapshot remain live."""
        return call(Tasks, lambda t: t.receipt(task_id, generation, run_id))

    @mcp.tool(description=TOOLS["propose_canvas_changes"])
    @anticipated
    def propose_canvas_changes(
        board_id: str, summary: str, actions: list[dict], proposer: str = "agent"
    ):
        """Submit proposed cards, assertions or edges to a board's proposal tray."""
        return call(Canvas, lambda c: c.propose(board_id, proposer, summary, actions))
