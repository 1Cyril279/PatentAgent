"""Bounded citation index for unique publications with one distinct target each."""

from collections import Counter, defaultdict, deque

import numpy as np

from tools.runtime import ResourceLimitError, checkpoint


def sparse_index(storage):
    from tools.search_tool import _safe_list

    numbers = storage.get_columns(["patent_number"]).patent_number.astype(str).tolist()
    lookup = {}
    for i, pn in enumerate(numbers):
        if not i % 8192:
            checkpoint()
        key = storage._citation_key(pn)
        if not key or len(pn) > 80 or key in lookup:
            raise ResourceLimitError("稀疏图要求唯一且长度不超过 80 的公开号，请缩小范围")
        lookup[key] = i

    order = {}
    targets = {}
    cols = ["patent_number", "publication_numbers", "family_members", "backward_citations", "cited_refs"]
    offset = 0
    for batch in storage.iter_batches(cols):
        checkpoint()
        names = list(batch)
        for j, values in enumerate(batch.itertuples(index=False, name=None), offset):
            row = dict(zip(names, values))
            source = numbers[j]
            order.setdefault(source, j)
            for col in ("publication_numbers", "family_members"):
                for alias in _safe_list(row.get(col)):
                    if lookup.get(storage._citation_key(alias)) != j:
                        raise ResourceLimitError("完整同族别名图超过内存预算，请缩小范围")
            for ref in _safe_list(row.get("backward_citations", row.get("cited_refs"))):
                pos = lookup.get(storage._citation_key(ref))
                target = numbers[pos] if pos is not None else ref
                if target == source:
                    continue
                if len(ref) > 80 or targets.setdefault(source, target) != target or len(targets) > 350_000:
                    raise ResourceLimitError("稀疏图超过每件 1 个目标或 35 万条边预算，请缩小范围")
                if pos is not None:
                    order.setdefault(target, pos)
        offset += len(batch)
    return order, targets


def _rank_and_path(order, edges, top_n, path_allowed):
    # All publications participate, including isolated nodes. With outdegree <= 1
    # the sparse transition is a scatter-add, with no division by outdegree.
    size = len(order)
    positions = {pn: i for i, pn in enumerate(order)}
    src = np.fromiter((positions[u] for u, _ in edges), dtype=np.int32)
    dst = np.fromiter((positions[v] for _, v in edges), dtype=np.int32)
    del positions
    dangling = np.ones(size, dtype=bool)
    dangling[src] = False
    degree = np.bincount(dst, minlength=size)
    probability = np.full(size, 1.0 / size)
    ranks = probability
    for _ in range(100):
        checkpoint()
        old = ranks
        incoming = np.bincount(dst, weights=old[src], minlength=size)
        ranks = .85 * (incoming + sum(old[dangling]) * probability) + (1 - .85) * probability
        if np.abs(old - ranks).sum() < size * 1e-6:
            break
    else:
        import networkx as nx
        raise nx.PowerIterationFailedConvergence(100)

    rounded = np.fromiter((round(float(x), 6) for x in ranks), dtype=float)
    winners = np.lexsort((-degree, -rounded))[:top_n]
    nodes = list(order)
    data = [{"patent_number": nodes[i], "pagerank": float(rounded[i]),
             "in_degree": int(degree[i]), "out_degree": int(not dangling[i])} for i in winners]
    paths, warning = [], ""
    if path_allowed:
        # Match DAG topological generation order and first-predecessor tie breaks.
        successor = np.full(size, -1, dtype=np.int32)
        successor[src] = dst
        predecessor = np.full(size, -1, dtype=np.int32)
        distance = np.zeros(size, dtype=np.int32)
        queue = deque(src[degree[src] == 0])
        end = -1
        while queue:
            u = queue.popleft()
            v = successor[u]
            if v < 0:
                continue
            degree[v] -= 1
            if distance[v] <= distance[u] or (
                distance[v] == distance[u] + 1 and u < predecessor[v]
            ):
                predecessor[v] = u
                distance[v] = distance[u] + 1
            if not degree[v]:
                queue.append(v)
                if end < 0 or distance[v] > distance[end]:
                    end = v
        if degree.any():
            warning = "内部网络含环，未将任意破环结果包装为关键路径。"
        else:
            path = []
            while end >= 0:
                path.append(nodes[end])
                end = predecessor[end]
            paths.append({"method": "dag_longest_path", "patent_numbers": path[::-1]})
    return data, paths, warning


def analyze_sparse(storage, top_n, audit):
    from itertools import combinations
    from tools.search_tool import _row_to_pseudo_patent
    from engine.citation import _safe_year

    order, targets = sparse_index(storage)
    edges = [(u, targets[u]) for u in order if u in targets and targets[u] in order]
    external = len(targets) - len(edges)
    groups = defaultdict(list)
    pairs = 0
    # Match the original known-set iteration for equal coupling counts.
    for source in set(storage.get_columns(["patent_number"]).patent_number.astype(str)):
        if source in targets:
            group = groups[targets[source]]
            pairs += len(group)
            if pairs > 2_000_000:
                raise ResourceLimitError("共引和耦合超过 200 万对预算，请缩小范围")
            group.append(source)
    coupling = Counter()
    # With outdegree <= 1 a pair cannot share two different targets.
    for group in groups.values():
        for pair in combinations(sorted(group), 2):
            coupling[pair] = 1
            if len(coupling) >= top_n:
                break
        if len(coupling) >= top_n:
            break
    del groups
    enabled = audit["edge_resolution_rate"] >= .2 and len(edges) >= 2
    data, paths, warning = _rank_and_path(order, edges, top_n, enabled)
    titles = storage.take_rows([order[d["patent_number"]] for d in data], ["title"])
    for item, title in zip(data, titles.title if "title" in titles else [""] * len(data)):
        item["title"] = str(title)[:100]
    columns = ["applicants", "ipc", "publication_date"]
    if not storage.field_coverage("publication_date"):
        columns.append("date")
    frame = storage.get_columns(columns)
    arrays = {name: frame[name].to_numpy() for name in frame}
    def row(pn):
        return {name: values[order[pn]] for name, values in arrays.items()}
    def year(pn):
        return _safe_year(_row_to_pseudo_patent(row(pn)))
    total = count = 0
    for i, (u, v) in enumerate(edges):
        if not i % 8192:
            checkpoint()
        a, b = year(u), year(v)
        if a > 0 and b > 0:
            total += abs(a - b)
            count += 1
    return (data, edges, external, len(targets), coupling, Counter(), enabled, paths,
            warning, total / max(count, 1), row)
