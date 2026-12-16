"""Social track (v5.73) — SO-1.7 graph query layer (narrow).

NetworkX's role, reimplemented natively in stdlib (no new
dependency): an IN-MEMORY query layer over typed edges the USER
asserted in the vault. Storage stays Markdown/SQLite (Wave 6);
this graph is rebuilt from files, never the database.

Hard rules, from the wave report:
- Edges are TYPED and carry PROVENANCE. An edge without a
  non-empty provenance is rejected — no edge from co-attendance,
  message frequency, shared surname/address, or photo
  co-occurrence, ever.
- NO centrality / importance score is computed or presented as a
  fact about a person. There is deliberately no centrality
  function in this module. "How do I know X?" (paths, mutuals,
  components) is the whole surface.
- No edge is ever inferred. add_edge requires stated
  provenance; inferred edges raise.

Stdlib only. Optional JSON serialisation (nodes + edges) with an
explicit path; no vault writes.
"""

import json
import logging
import os
import tempfile
from collections import deque
from datetime import datetime, timezone

log = logging.getLogger(__name__)


class GraphError(ValueError):
    pass


class PeopleGraph:
    """Directed typed-edge graph with an undirected query view."""

    def __init__(self):
        self.nodes = set()
        self.edges = []  # dicts: a, b, type, provenance

    def add_edge(self, a, b, edge_type, provenance):
        """Add a user-stated typed edge. provenance must be a
        non-empty string naming where the user stated it (e.g.
        'user_stated 2026-10-25', 'vault:people/<slug>'). Empty
        provenance, self-edges, and inferred edges are rejected."""
        a, b = str(a or "").strip(), str(b or "").strip()
        edge_type = str(edge_type or "").strip()
        provenance = str(provenance or "").strip()
        if not a or not b:
            raise GraphError("edge endpoints must be non-empty")
        if a == b:
            raise GraphError("self-edges are not people edges")
        if not edge_type:
            raise GraphError("edge type must be non-empty")
        if not provenance:
            raise GraphError(
                "edge provenance is required: only user-stated "
                "edges may be recorded, never inferred ones")
        edge = {"a": a, "b": b, "type": edge_type,
                "provenance": provenance}
        if edge in self.edges:
            # Exact duplicate edge: skip the append (C-8).
            return edge
        self.nodes.add(a)
        self.nodes.add(b)
        self.edges.append(edge)
        return self.edges[-1]

    def neighbours(self, person):
        """[(neighbour, edge_type, direction)] where direction is
        'out' (person -> neighbour) or 'in' (neighbour -> person).
        Sorted for stable output."""
        out = []
        for edge in self.edges:
            if edge["a"] == person:
                out.append((edge["b"], edge["type"], "out"))
            elif edge["b"] == person:
                out.append((edge["a"], edge["type"], "in"))
        return sorted(out)

    def _undirected_adjacency(self):
        adjacency = {node: set() for node in self.nodes}
        for edge in self.edges:
            adjacency[edge["a"]].add(edge["b"])
            adjacency[edge["b"]].add(edge["a"])
        return adjacency

    def shortest_path(self, a, b):
        """Shortest 'how do I know X?' path as a node list, or
        None when disconnected. BFS over the undirected view."""
        if a not in self.nodes or b not in self.nodes:
            return None
        if a == b:
            return [a]
        adjacency = self._undirected_adjacency()
        prev = {a: None}
        queue = deque([a])
        while queue:
            current = queue.popleft()
            for nxt in sorted(adjacency[current]):
                if nxt not in prev:
                    prev[nxt] = current
                    if nxt == b:
                        path = [b]
                        while prev[path[-1]] is not None:
                            path.append(prev[path[-1]])
                        return list(reversed(path))
                    queue.append(nxt)
        return None

    def mutuals(self, a, b):
        """Common neighbours of a and b, sorted. Mutual
        connections only — never a closeness or importance
        claim."""
        adj = self._undirected_adjacency()
        if a not in adj or b not in adj:
            return []
        return sorted(adj[a] & adj[b])

    def components(self):
        """Connected components as sorted lists, sorted by first
        member. Circles, not rankings."""
        adjacency = self._undirected_adjacency()
        seen = set()
        groups = []
        for node in sorted(adjacency):
            if node in seen:
                continue
            group, stack = [], [node]
            seen.add(node)
            while stack:
                current = stack.pop()
                group.append(current)
                for nxt in adjacency[current]:
                    if nxt not in seen:
                        seen.add(nxt)
                        stack.append(nxt)
            groups.append(sorted(group))
        return sorted(groups)

    def to_json(self):
        return {"nodes": sorted(self.nodes), "edges": self.edges}

    @classmethod
    def from_json(cls, data):
        if not isinstance(data, dict):
            raise GraphError("graph JSON must be an object, "
                             f"got {type(data).__name__}")
        if "edges" not in data and "nodes" not in data:
            raise GraphError(
                "graph JSON must carry nodes and/or edges, "
                f"got keys {sorted(str(k) for k in data)}")
        edges = data.get("edges", [])
        if not isinstance(edges, list):
            raise GraphError("graph JSON edges must be a list, "
                             f"got {type(edges).__name__}")
        nodes = data.get("nodes", [])
        if not isinstance(nodes, list):
            raise GraphError("graph JSON nodes must be a list, "
                             f"got {type(nodes).__name__}")
        graph = cls()
        for edge in edges:
            if not isinstance(edge, dict):
                raise GraphError("graph JSON edge is not an object, "
                                 f"got {type(edge).__name__}")
            missing = [key for key in ("a", "b", "type", "provenance")
                       if key not in edge]
            if missing:
                raise GraphError(
                    "graph JSON edge is missing "
                    + ", ".join(missing))
            for key in ("a", "b", "type", "provenance"):
                if not isinstance(edge[key], str):
                    raise GraphError(
                        f"graph JSON edge {key} must be a string, "
                        f"got {type(edge[key]).__name__}")
            graph.add_edge(edge["a"], edge["b"],
                           edge["type"], edge["provenance"])
        for node in nodes:
            if not isinstance(node, str) or not node.strip():
                raise GraphError(
                    "graph JSON node must be a non-empty string, "
                    f"got {node!r}")
            graph.nodes.add(node)
        return graph


def save_graph(graph, path):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=parent, prefix=".people-graph-",
                               suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(graph.to_json(), handle, indent=1, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def _quarantine_corrupt_file(path):
    """Move a corrupt graph file aside, keeping its exact bytes.

    Same C3-F2 shape as the permission store's quarantine:
    `<name>.corrupt-<YYYYMMDD-HHMMSS>` next to the file, counter
    suffix on a same-second repeat. Returns the quarantine name,
    or None when the rename itself fails (the refusal then names
    the original file and says it could not be set aside). Never
    deletes.
    """
    path = str(path)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    base = f"{path}.corrupt-{stamp}"
    target = base
    n = 2
    while os.path.exists(target):
        target = f"{base}-{n}"
        n += 1
    try:
        os.replace(path, target)
    except OSError:
        return None
    return target


def load_graph(path):
    """Load a graph saved by save_graph.

    A corrupt file (bad JSON, bad UTF-8, or well-formed JSON with
    the wrong shape) is quarantined next to itself (see
    _quarantine_corrupt_file) and the load refuses loudly with
    GraphError — the corrupt bytes are never deleted and never
    silently replaced by an empty graph. A missing file still
    raises FileNotFoundError, as before: there is nothing to
    quarantine.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return PeopleGraph.from_json(data)
    except FileNotFoundError:
        raise
    except (ValueError, AttributeError, KeyError, TypeError) as exc:
        # #20: the corrupt file used to raise with the bytes left in
        # place, so every later load raised again and the caller had
        # no way forward. Quarantine it and refuse loudly.
        target = _quarantine_corrupt_file(path)
        log.warning("people graph %s looks damaged (%s); set aside as %s",
                    path, exc, target)
        if target is None:
            where = (f"it could not be set aside ({path} is still "
                     f"there) — nothing was deleted")
        else:
            where = f"it was set aside as {target} — nothing was deleted"
        raise GraphError(
            f"The people graph at {path} could not be read ({exc}); "
            f"{where}. Save a new graph to start fresh, or restore "
            f"the set-aside file."
        ) from exc


# ---------------------------------------------------------------------------
# Wave 4f (W-48) — the population seam + default store.
#
# The module's hard rule stands: edges are TYPED and carry
# PROVENANCE, and no edge is ever inferred — not from
# co-attendance, message frequency, a shared surname, or photo
# co-occurrence. That rules OUT the contacts-import /
# calendar-attendees / message-history seams the plan listed:
# every one of them would manufacture edges the user never
# stated. The only seam the rule allows is MANUAL user-stated
# entry: the owner tells VYUK a connection ("Priya is my
# sister"), and remember_connection stores it with provenance
# "user_stated <date>". The graph persists at
# data/people_graph.json; a missing file is an empty graph,
# never an error.
# ---------------------------------------------------------------------------

_PEOPLE_GRAPH_FILENAME = "people_graph.json"


def default_graph_path() -> str:
    """The graph's home: data/people_graph.json."""
    from .profiles import profile_store_path

    return str(profile_store_path(_PEOPLE_GRAPH_FILENAME))


def load_default_graph(path=None) -> "PeopleGraph":
    """The stored graph, or an empty one when no graph has
    been saved yet. A corrupt file still refuses loudly
    (load_graph quarantines it) — a damaged graph is never
    silently replaced by an empty one."""
    resolved = path if path is not None else default_graph_path()
    if not os.path.exists(resolved):
        return PeopleGraph()
    return load_graph(resolved)


def save_default_graph(graph, path=None) -> str:
    """Persist the graph to its default home. Returns the path."""
    return save_graph(graph, path if path is not None
                      else default_graph_path())
