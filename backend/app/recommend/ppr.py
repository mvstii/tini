"""PPR aday skoru (saf): profil + grafik matrisi + bilinen sanatçılar -> gerekçeli adaylar.

Skor, tohum vektörlerine göre doğrusaldır: ham skor = Σ_i w_i · r_i, r_i = (1-α) Σ_k α^k S^k e_i.
Bu yüzden her adayın skoru tohum katkılarının toplamıdır; gerekçe bu toplamdan okunur, sonradan
uydurulmaz. Awful (sert kaçınma) düğümleri her adımda maskelenir (budanır, içinden yayılım olmaz);
Bad/Meh gibi yumuşak kaçınma sanatçıları negatif tohumdur (ceza). Yenilik bonusu adaya özgü bir
çarpandır, payları değiştirmez.
"""
import threading
from dataclasses import dataclass

import numpy as np

from app.config import RecommendSettings
from app.graph.matrix import GraphMatrix


@dataclass(frozen=True)
class Reason:
    seed_id: int
    share: float  # bu tohumun pozitif katkılar içindeki payı (0–1)
    contribution: float  # w_i · r_i[aday]
    is_anchor: bool


@dataclass(frozen=True)
class Candidate:
    artist_id: int
    score: float  # nihai (yenilik dahil)
    raw: float  # Σ katkılar (ceza dahil)
    novelty: float
    penalty: float  # kaçınma tohumlarından gelen ceza (>= 0, ham ölçekte)
    reasons: list[Reason]


def _seeds(profile: dict, cfg: RecommendSettings) -> tuple[dict[int, float], dict[int, float]]:
    """(pozitif tohum -> ağırlık, negatif tohum -> ağırlık<0). Sert kaçınma tohum olmaz."""
    anchors = {a["artist_id"] for a in profile.get("anchors", [])}
    pos: dict[int, float] = {}
    for c in profile.get("clusters", []):
        for a in c["artists"]:
            pos[a["artist_id"]] = a["affinity"]
    for a in profile.get("unclustered", []):
        pos[a["artist_id"]] = a["affinity"]
    pos = {k: v * (cfg.anchor_boost if k in anchors else 1.0) for k, v in pos.items()}
    neg = {
        a["artist_id"]: -cfg.bad_penalty_beta * a["strength"]
        for a in profile.get("avoid", [])
        if not a["hard"]
    }
    return pos, neg


def _top(weights: dict[int, float], limit: int, sign: int) -> list[tuple[int, float]]:
    return sorted(weights.items(), key=lambda kv: (-sign * kv[1], kv[0]))[:limit]


def _novelty(gm: GraphMatrix) -> np.ndarray:
    deg = np.diff(gm.matrix.indptr)
    srt = np.sort(deg)
    pct = (np.searchsorted(srt, deg, "left") + np.searchsorted(srt, deg, "right")) / (2 * deg.size)
    return 1.0 - pct


@dataclass(frozen=True)
class Propagated:
    seed_ids: np.ndarray
    w: np.ndarray
    acc: np.ndarray  # (düğüm, tohum): tohum başına PPR vektörleri
    mask: np.ndarray
    seed_pos: np.ndarray
    raw: np.ndarray
    final: np.ndarray
    novelty: np.ndarray


# Yoğun (düğüm × tohum) yayılım çağrı başına ~100 MB ayırır; süreçte aynı anda en çok biri koşar.
_dense_lock = threading.Lock()


def _prepare(
    gm: GraphMatrix, profile: dict, cfg: RecommendSettings
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    """(tohum kimlikleri, ağırlıklar, tohum düğümleri, sert kaçınma maskesi); pozitif tohum
    yoksa None."""
    pos_w, neg_w = _seeds(profile, cfg)
    pos = [(a, w) for a, w in _top(pos_w, cfg.max_seeds, +1) if gm.position(a) is not None]
    neg = [(a, w) for a, w in _top(neg_w, cfg.max_negative_seeds, -1) if gm.position(a) is not None]
    if not pos:
        return None

    seeds = sorted(pos + neg)  # artist_id'ye göre: sütun sırası girdi sırasından bağımsız
    seed_ids = np.array([a for a, _ in seeds], dtype=np.int64)
    w = np.array([x for _, x in seeds], dtype=np.float32)
    seed_pos = np.array([gm.position(int(a)) for a in seed_ids])

    n = gm.node_ids.size
    mask = np.ones(n, dtype=np.float32)
    for a in profile.get("avoid", []):
        if a["hard"] and (p := gm.position(a["artist_id"])) is not None:
            mask[p] = 0.0
    return seed_ids, w, seed_pos, mask


def propagate(gm: GraphMatrix, profile: dict, cfg: RecommendSettings) -> Propagated | None:
    prepared = _prepare(gm, profile, cfg)
    if prepared is None:
        return None
    seed_ids, w, seed_pos, mask = prepared

    with _dense_lock:
        cur = np.zeros((gm.node_ids.size, seed_ids.size), dtype=np.float32)
        cur[seed_pos, np.arange(seed_ids.size)] = 1.0
        cur *= mask[:, None]
        acc = cur.copy()
        for _ in range(cfg.ppr_iterations):
            cur = gm.matrix @ cur
            cur *= cfg.ppr_alpha
            cur *= mask[:, None]
            acc += cur
        del cur
        acc *= 1.0 - cfg.ppr_alpha

        raw = acc @ w
    novelty = _novelty(gm)
    final = raw * (1.0 + cfg.novelty_gamma * novelty)
    return Propagated(seed_ids, w, acc, mask, seed_pos, raw, final, novelty)


def artist_scores(gm: GraphMatrix, profile: dict, cfg: RecommendSettings) -> dict[int, float]:
    """Graftaki her sanatçının nihai PPR skoru (yalnız sinyali olanlar, skor != 0).

    score_candidates ile aynı hesap; kaçınma/bilinen maskesi uygulanmaz (aktif öğrenme için
    oylanmış sanatçılar da dâhil edilir). Tohum katkıları gerekmediğinden doğrusallıkla tek
    vektör yayılır: bellek O(düğüm)."""
    prepared = _prepare(gm, profile, cfg)
    if prepared is None:
        return {}
    _, w, seed_pos, mask = prepared
    cur = np.zeros(gm.node_ids.size)
    np.add.at(cur, seed_pos, w)  # aynı sanatçı hem pozitif hem negatif tohumsa katkılar toplanır
    cur *= mask
    acc = cur.copy()
    for _ in range(cfg.ppr_iterations):
        cur = gm.matrix @ cur
        cur *= cfg.ppr_alpha
        cur *= mask
        acc += cur
    acc *= 1.0 - cfg.ppr_alpha
    final = acc * (1.0 + cfg.novelty_gamma * _novelty(gm))
    nz = np.flatnonzero(final != 0)
    return {int(gm.node_ids[i]): float(final[i]) for i in nz}


def _reasons(
    prop: Propagated, c: int, anchors: set[int], cfg: RecommendSettings
) -> list[Reason]:
    """Düğüm c için tohum katkılarının pozitif paylarından gerekçeler (doğrusal ayrışım)."""
    contrib = prop.acc[c] * prop.w
    positive = np.where(contrib > 0, contrib, 0.0)
    total = float(positive.sum())
    top = np.lexsort((prop.seed_ids, -positive))[: cfg.reason_count]
    return [
        Reason(int(prop.seed_ids[i]), float(positive[i] / total), float(contrib[i]),
               int(prop.seed_ids[i]) in anchors)
        for i in top
        if positive[i] > 0
    ]


def explain(
    gm: GraphMatrix, profile: dict, artist_ids: set[int], cfg: RecommendSettings,
    prop: Propagated | None = None,
) -> dict[int, tuple[float, list[Reason]]]:
    """Verilen sanatçılar için (nihai skor, gerekçeler); graftaki olmayanlar dönmez.

    Bilinen/kaçınılan maskesi yok: takip edilen sanatçılar zaten profilin tohumlarıdır.
    `prop` verilirse (aynı gm/profil/cfg için `propagate` sonucu) yayılım yeniden hesaplanmaz."""
    if not artist_ids:  # yayını olan takip yoksa PPR yayılımı boşa çalışmasın
        return {}
    prop = prop if prop is not None else propagate(gm, profile, cfg)
    if prop is None:
        return {}
    anchors = {a["artist_id"] for a in profile.get("anchors", [])}
    out: dict[int, tuple[float, list[Reason]]] = {}
    for a in sorted(artist_ids):
        if (p := gm.position(a)) is not None:
            out[a] = (float(prop.final[p]), _reasons(prop, p, anchors, cfg))
    return out


def score_candidates(
    gm: GraphMatrix, profile: dict, known: set[int], cfg: RecommendSettings,
    prop: Propagated | None = None,
) -> list[Candidate]:
    prop = prop if prop is not None else propagate(gm, profile, cfg)
    if prop is None:
        return []
    w, acc, mask, seed_pos = prop.w, prop.acc, prop.mask, prop.seed_pos
    raw, final, novelty = prop.raw, prop.final, prop.novelty
    n = gm.node_ids.size

    blocked = np.zeros(n, dtype=bool)
    blocked[mask == 0.0] = True
    blocked[seed_pos] = True
    for a in profile.get("avoid", []):
        if (p := gm.position(a["artist_id"])) is not None:
            blocked[p] = True
    for a in known:
        if (p := gm.position(a)) is not None:
            blocked[p] = True

    cand = np.flatnonzero((final > 0) & ~blocked)
    order = cand[np.lexsort((gm.node_ids[cand], -final[cand]))][: cfg.candidate_top_n]

    anchors = {a["artist_id"] for a in profile.get("anchors", [])}
    out: list[Candidate] = []
    for c in order:
        contrib = acc[c] * w
        reasons = _reasons(prop, int(c), anchors, cfg)
        out.append(
            Candidate(
                int(gm.node_ids[c]), float(final[c]), float(raw[c]), float(novelty[c]),
                float(-contrib[contrib < 0].sum()), reasons,
            )
        )
    return out
