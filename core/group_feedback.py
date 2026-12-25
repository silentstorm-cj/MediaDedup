"""Conflict-free presentation grouping for explicit user negative pairs."""


def filter_segment_edges(edges, ignored_pair, kinds=("segment",)):
    """Return non-rejected segment-tier edges before they can consume endpoints.

    `kinds` 限定放行的边类型（如 "segment" / "video_contained"）：这些类型是
    「二元关系」而非等价类，调用方对它们逐边独立成组。
    """
    return {key: value for key, value in edges.items()
            if value[0] in kinds and not ignored_pair(*key)}


def split_group_by_ignored_pairs(files, ignored_pairs, pair_key):
    """Greedily partition one candidate group so no rejected pair reappears.

    Order is deterministic from the caller. Greedy clique splitting is conservative:
    it may create more small groups than necessary, but cannot reconnect A-B via C.
    """
    parts = []
    for media in files:
        target = next((part for part in parts if all(
            pair_key(media.path, prior.path) not in ignored_pairs for prior in part)), None)
        if target is None:
            parts.append([media])
        else:
            target.append(media)
    return parts
