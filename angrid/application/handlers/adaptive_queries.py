"""Manage continuation state for budgeted geometry queries."""

from uuid import uuid4

from ...core.errors import WorldError
from ..sentinels import _OMITTED


class AdaptiveQueryHandlers:
    def _cell_query_page(self, name, context, advance, **options):
        """Keep the remaining work on an immutable snapshot for the next cell-only call."""
        def page():
            result, more = advance(**options)
            result = {**context, **result}
            if more:
                token = uuid4().hex
                with self._lock:
                    self._pending_cell_queries[token] = (name, context, advance)
                    if len(self._pending_cell_queries) > 8:
                        self._pending_cell_queries.popitem(last=False)
                result["continuation_ref"] = token
            return result

        return page

    def _resume_cell_query(self, name, continuation_ref, branch, step, **options):
        with self._lock:
            entry = self._pending_cell_queries.get(continuation_ref) if isinstance(continuation_ref, str) else None
            if entry is None or entry[0] != name:
                raise WorldError("unknown or expired continuation_ref for this cell operation")
            _, context, advance = entry
            if ((branch is not _OMITTED and branch != context["branch"]) or
                    (step is not _OMITTED and (type(step) is not int or step != context["step"]))):
                raise WorldError("continuation_ref belongs to a different snapshot")
            del self._pending_cell_queries[continuation_ref]
        return self._cell_query_page(name, context, advance, **options)

    def _adaptive_query(self, context, start):
        """Bind a resumable frontier to its captured world, separately from editing history."""
        pending = []

        def run(operation):
            pending.clear()
            result = {**context, **operation()}
            if pending:
                token = uuid4().hex
                with self._lock:
                    self._pending_queries[token] = (context, run, pending.pop())
                    if len(self._pending_queries) > 8:
                        self._pending_queries.popitem(last=False)
                result["continuation_ref"] = token
            return result

        return lambda: run(lambda: start(pending.append))

    def _resume_geometry_query(self, continuation_ref, max_cells, triangle_budget=None, branch=_OMITTED):
        if not isinstance(continuation_ref, str) or continuation_ref not in self._pending_queries:
            raise WorldError("unknown or expired continuation_ref")
        for name, value in (("max_cells", max_cells), ("triangle_budget", triangle_budget)):
            if name == "triangle_budget" and value is None:
                continue
            if type(value) is not int or not 1 <= value <= 1_000_000:
                raise WorldError(f"{name} must be an integer between 1 and 1000000")
        context, run, resume = self._pending_queries[continuation_ref]
        if branch is not _OMITTED and branch != context["branch"]:
            raise WorldError("continuation_ref belongs to a different branch")
        del self._pending_queries[continuation_ref]
        return lambda: run(lambda: resume(max_cells, triangle_budget=triangle_budget))
