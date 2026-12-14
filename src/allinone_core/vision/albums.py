"""Representative selection and independent cross-album evidence."""
from .buffalo import MAX_DISTANCE, MIN_FACES

MIN_COVERAGE = .60
MIN_COVERAGE_LEAD = .20
MAX_REPRESENTATIVES = 5
MIN_ALBUM_MATCHES = 2


def unit_vectors(faces):
    import numpy as np

    vectors = np.stack([face.embedding for face in faces]).astype(np.float64)
    return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)


def pick_representatives(group, *, quality):
    """Choose a central face and varied views from the stronger detections."""
    if len(group) <= MAX_REPRESENTATIVES:
        return tuple(group)

    import numpy as np

    candidates = sorted(group, key=quality, reverse=True)[:3 * MAX_REPRESENTATIVES]
    vectors = unit_vectors(candidates)
    distances = 1 - vectors @ vectors.T
    selected = [int(np.argmin(distances.mean(axis=1)))]
    while len(selected) < MAX_REPRESENTATIVES:
        nearest = distances[:, selected].min(axis=1)
        nearest[selected] = -np.inf
        selected.append(int(nearest.argmax()))
    return tuple(candidates[i] for i in selected)


def primary_review(dominant, runner_up, usable, *, min_faces=MIN_FACES, coverage=MIN_COVERAGE):
    if not usable or dominant < max(MIN_FACES, min_faces):
        return '主角群的照片不足'
    if dominant / usable < coverage:
        return '主角群的照片覆蓋不足'
    if (dominant - runner_up) / usable < MIN_COVERAGE_LEAD:
        return '前兩個人物群的覆蓋接近'
    return ''


def independent_pairs(distances, max_distance):
    """Maximum cardinality, then least total distance, without reusing a face."""
    import numpy as np
    from scipy.optimize import linear_sum_assignment

    penalty = 1 + 2 * min(distances.shape)
    rows, cols = linear_sum_assignment(np.where(distances <= max_distance, distances, penalty))
    return [(i, j) for i, j in zip(rows, cols) if distances[i, j] <= max_distance]


def complete_groups(ids, ranked_edges):
    """Only merge groups if every cross-pair has independent evidence."""
    ranked_edges = list(ranked_edges)
    edges = {frozenset(edge) for edge in ranked_edges}
    members = {ident: [ident] for ident in ids}
    for left, right in ranked_edges:
        a, b = members[left], members[right]
        if a is not b and all(frozenset((u, v)) in edges for u in a for v in b):
            merged = a + b
            for ident in merged:
                members[ident] = merged
    return [group for ident, group in members.items() if group[0] == ident and len(group) > 1]


def supported_pairs(profiles, max_distance=MAX_DISTANCE):
    import numpy as np

    if len(profiles) < 2:
        return []
    width = max(len(profile.representatives) for profile in profiles.values())
    dimension = next(iter(profiles.values())).representatives[0][1].size
    ids = sorted(profiles)
    normalized = np.zeros((len(ids), width, dimension), dtype=np.float64)
    digests, fingerprints = [], []
    for index, ident in enumerate(ids):
        profile = profiles[ident]
        fingerprints.append(set(profile.fingerprints))
        digests.append([digest for digest, _ in profile.representatives])
        for position, (_, vector) in enumerate(profile.representatives):
            values = vector.astype(np.float64)
            normalized[index, position] = values / np.linalg.norm(values)

    supported = []
    for left in range(len(ids) - 1):
        # Screen each pair cheaply before computing independent assignments.
        remaining = len(ids) - left - 1
        similarities = normalized[left] @ normalized[left + 1:].reshape(-1, dimension).T
        distances = np.clip(1 - similarities.reshape(width, remaining, width).transpose(1, 0, 2), 0, 2)
        close = distances <= max_distance
        candidates = np.flatnonzero((close.any(axis=2).sum(axis=1) >= MIN_ALBUM_MATCHES)
                                   & (close.any(axis=1).sum(axis=1) >= MIN_ALBUM_MATCHES))
        for offset in candidates:
            right = left + 1 + offset
            shared = fingerprints[left] & fingerprints[right]
            lhs = [i for i, digest in enumerate(digests[left]) if digest not in shared]
            rhs = [i for i, digest in enumerate(digests[right]) if digest not in shared]
            if min(len(lhs), len(rhs)) < MIN_ALBUM_MATCHES:
                continue
            matrix = distances[offset][np.ix_(lhs, rhs)]
            matches = sorted(matrix[i, j] for i, j in independent_pairs(matrix, max_distance))
            if len(matches) >= MIN_ALBUM_MATCHES:
                supported.append((matches[MIN_ALBUM_MATCHES - 1], -len(matches), ids[left], ids[right]))
    return sorted(supported)
