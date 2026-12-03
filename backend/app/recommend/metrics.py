"""Faz 5 değerlendirme ölçütleri (saf): olay kayıtlarından hesaplanır, veritabanına dokunmaz.

Liste öğesinin sonucu, sanatçısına liste tarihinden sonra verilen son oydur (`outcomes.py` ile
aynı tanım). Örnek sayıları her zaman raporlanır; `min_sample` altındaki oranlar güvenilmez
sayılır (rapor "yetersiz veri" der).
"""
import random
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime

from app.recommend.outcomes import ArtistVote


@dataclass(frozen=True)
class EvalItem:
    list_id: int
    position: int
    artist_id: int
    slot: str
    score: float
    list_created_at: datetime


@dataclass(frozen=True)
class TrackVote:
    id: int
    track_id: int
    vote: int
    created_at: datetime


@dataclass(frozen=True)
class PoolEvent:
    track_id: int
    state: str
    created_at: datetime


@dataclass
class SlotStat:
    presented: int = 0
    voted: int = 0  # liste sonrası oyu olan öğe
    good: int = 0  # liste sonrası son oy >= good
    objected: int = 0  # gerekçe itirazı

    @property
    def good_rate(self) -> float | None:
        return self.good / self.voted if self.voted else None


@dataclass
class Report:
    slots: dict[str, SlotStat] = field(default_factory=dict)
    overall: SlotStat = field(default_factory=SlotStat)
    rank_corr: float | None = None  # skor <-> sonraki oy (Spearman)
    rank_corr_n: int = 0
    # slot -> (Spearman, n, ortalama skor): karışım etkisini (Simpson) ayırmak için slot içi
    slot_corr: dict[str, tuple[float | None, int, float]] = field(default_factory=dict)
    unheard_pooled: int = 0
    unheard_voted: int = 0
    unheard_good: int = 0

    @property
    def objection_rate(self) -> float | None:
        o = self.overall
        return o.objected / o.presented if o.presented else None

    @property
    def unheard_good_rate(self) -> float | None:
        return self.unheard_good / self.unheard_voted if self.unheard_voted else None


def _ranks(xs: list[float]) -> list[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    out = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            out[order[k]] = (i + j) / 2 + 1  # bağlarda ortalama sıra
        i = j + 1
    return out


def spearman(xs: list[float], ys: list[float]) -> float | None:
    """Sıra korelasyonu; 3'ten az çift veya sabit dizi için None."""
    n = len(xs)
    if n < 3:
        return None
    rx, ry = _ranks(xs), _ranks(ys)
    mx, my = sum(rx) / n, sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry, strict=True))
    dx = sum((a - mx) ** 2 for a in rx)
    dy = sum((b - my) ** 2 for b in ry)
    if dx == 0 or dy == 0:
        return None
    return num / (dx * dy) ** 0.5


def evaluate_items(
    items: Iterable[EvalItem],
    votes: Iterable[ArtistVote],
    feedback: set[tuple[int, int]],
    good: int = 4,
) -> Report:
    by_artist: dict[int, list[ArtistVote]] = {}
    for v in sorted(votes, key=lambda v: v.id):
        by_artist.setdefault(v.artist_id, []).append(v)
    rep = Report()
    scores: list[float] = []
    last_votes: list[float] = []
    by_slot: dict[str, tuple[list[float], list[float]]] = {}
    for it in items:
        stat = rep.slots.setdefault(it.slot, SlotStat())
        for s in (stat, rep.overall):
            s.presented += 1
            if (it.list_id, it.position) in feedback:
                s.objected += 1
        later = [v for v in by_artist.get(it.artist_id, []) if v.created_at > it.list_created_at]
        if not later:
            continue
        last = later[-1].vote
        for s in (stat, rep.overall):
            s.voted += 1
            if last >= good:
                s.good += 1
        if it.slot != "fresh":  # albüm kartı skoru PPR skoru değil, yenilik çarpanlıdır
            scores.append(it.score)
            last_votes.append(float(last))
            xs, ys = by_slot.setdefault(it.slot, ([], []))
            xs.append(it.score)
            ys.append(float(last))
    rep.rank_corr = spearman(scores, last_votes)
    rep.rank_corr_n = len(scores)
    for slot, (xs, ys) in by_slot.items():
        rep.slot_corr[slot] = (spearman(xs, ys), len(xs), sum(xs) / len(xs))
    return rep


def evaluate_unheard(
    rep: Report, pool_events: Iterable[PoolEvent], votes: Iterable[TrackVote], good: int = 4
) -> None:
    """Havuza giren (sola kaydırılan) parçalardan sonradan oylananların Good+ oranı."""
    first_pooled: dict[int, datetime] = {}
    for e in pool_events:
        if e.state == "pooled":
            first_pooled[e.track_id] = min(
                e.created_at, first_pooled.get(e.track_id, e.created_at)
            )
    last: dict[int, TrackVote] = {}
    for v in sorted(votes, key=lambda v: v.id):
        t = first_pooled.get(v.track_id)
        if t is not None and v.created_at > t:
            last[v.track_id] = v
    rep.unheard_pooled = len(first_pooled)
    rep.unheard_voted = len(last)
    rep.unheard_good = sum(1 for v in last.values() if v.vote >= good)


@dataclass
class SourceStat:
    voted: int = 0  # kaynağı bilinen kartlarda, parça başına son oy
    good: int = 0
    unheard: int = 0  # "Dinlemedim" denen ayrı parça

    @property
    def good_rate(self) -> float | None:
        return self.good / self.voted if self.voted else None

    @property
    def unheard_rate(self) -> float | None:
        total = self.voted + self.unheard
        return self.unheard / total if total else None


OVERALL = "genel"


def evaluate_sources(
    votes: Iterable[tuple[int, int, int, str | None]],
    unheard: Iterable[tuple[int, str | None]],
    good: int = 4,
) -> dict[str, SourceStat]:
    """Kuyruk kartı kaynağına göre Good+ ve Dinlemedim oranı (kalite koruması ölçütü).

    `votes`: (olay id, parça, oy, kaynak); `unheard`: (parça, kaynak). Kaynağı NULL olan
    (eski istemci) olaylar sayılmaz. `OVERALL` anahtarı tüm kaynaklı kartların toplamıdır.
    Parça başına son oy sayılır; aynı kaynaktan aynı parçaya birden çok Dinlemedim tek sayılır.
    """
    last: dict[int, tuple[int, str]] = {}
    for _, track, vote, source in sorted(votes, key=lambda v: v[0]):
        if source is not None:
            last[track] = (vote, source)
    out: dict[str, SourceStat] = {}
    for vote, source in last.values():
        for key in (source, OVERALL):
            st = out.setdefault(key, SourceStat())
            st.voted += 1
            st.good += 1 if vote >= good else 0
    pairs = {(t, s) for t, s in unheard if s is not None}
    for source in (s for _, s in pairs):
        out.setdefault(source, SourceStat()).unheard += 1
    if pairs:
        out.setdefault(OVERALL, SourceStat()).unheard += len({t for t, _ in pairs})
    return out


def format_sources(stats: dict[str, SourceStat], min_sample: int) -> list[str]:
    """Kalite koruması: sonda+joker Good+ oranı genel ortalamanın >= %60'ı; Dinlemedim < %50."""
    if not stats:
        return ["Kaynak bazlı ölçüm: veri yok (kaynağı kayıtlı oy yok)"]
    lines = ["Kuyruk kartı kaynağına göre (kaynağı kayıtlı olaylar):"]
    for name in sorted(stats, key=lambda k: (k == OVERALL, k)):
        s = stats[name]
        warn = " (yetersiz veri)" if s.voted + s.unheard < min_sample else ""
        lines.append(
            f"  {name:<10} oylanan {s.voted}; Good+ {_pct(s.good_rate)}; "
            f"Dinlemedim {_pct(s.unheard_rate)} ({s.unheard}){warn}"
        )
    pj = SourceStat()
    for k in ("probe", "joker"):
        if k in stats:
            pj.voted += stats[k].voted
            pj.good += stats[k].good
            pj.unheard += stats[k].unheard
    overall = stats.get(OVERALL)
    if pj.voted and overall and overall.good_rate:
        ratio = (pj.good_rate or 0.0) / overall.good_rate
        lines.append(
            f"  sonda+joker Good+ / genel: {_pct(ratio)} (eşik >= %60); "
            f"Dinlemedim {_pct(pj.unheard_rate)} (eşik < %50)"
        )
    return lines


def _pct(x: float | None) -> str:
    return "—" if x is None else f"%{x * 100:.0f}"


def format_report(rep: Report, min_sample: int) -> list[str]:
    def rate(s: SlotStat) -> str:
        warn = " (yetersiz veri)" if s.voted < min_sample else ""
        return f"Good+ {_pct(s.good_rate)} ({s.good}/{s.voted} oylanan){warn}"

    o = rep.overall
    lines = [
        f"Sunulan öğe: {o.presented}, liste sonrası oylanan: {o.voted}",
        f"Önerilenin Good+ oranı: {rate(o)}",
    ]
    for name in ("familiar", "unheard", "explore", "far", "fresh"):
        s = rep.slots.get(name)
        if s is None:
            continue
        if name == "fresh":  # albüm kartı, oylanamaz
            lines.append(
                f"  {name:<9} sunulan {s.presented}, sanatçıya sonradan Good+ {s.good}/{s.voted}"
            )
        else:
            lines.append(f"  {name:<9} sunulan {s.presented}; {rate(s)}")
    corr_warn = " (yetersiz veri)" if rep.rank_corr_n < min_sample else ""
    corr = "—" if rep.rank_corr is None else f"{rep.rank_corr:+.2f}"
    lines.append(f"Skor ↔ sonraki oy sıra korelasyonu: {corr} (n={rep.rank_corr_n}){corr_warn}")
    for name in ("familiar", "unheard", "explore", "far"):
        if name not in rep.slot_corr:
            continue
        rho, n, mean = rep.slot_corr[name]
        txt = "—" if rho is None else f"{rho:+.2f}"
        warn_s = " (yetersiz veri)" if n < min_sample else ""
        lines.append(f"  {name:<9} slot içi ρ {txt} (n={n}), ortalama skor {mean:.3f}{warn_s}")
    lines.append(
        f"Gerekçe itiraz oranı: {_pct(rep.objection_rate)} ({o.objected}/{o.presented})"
    )
    warn = " (yetersiz veri)" if rep.unheard_voted < min_sample else ""
    lines.append(
        f"Unheard'in sonradan Good+ oranı: {_pct(rep.unheard_good_rate)} "
        f"({rep.unheard_good}/{rep.unheard_voted} oylanan, havuz {rep.unheard_pooled}){warn}"
    )
    return lines


@dataclass(frozen=True)
class PredStep:
    """Yeniden oynatılan tek oy adımı. predicted None: tahmin yok (MAE paydasına girmez)."""
    actual: int
    predicted: int | None
    seed: bool  # hedef sanatçının önceki (başka parça) oyu var: öz-sanatçı tohumu
    artist_loo: int | None  # aynı sanatçının önceki oyları çıkarılmış tahmin
    n_votes: int  # adım öncesi güncel (farklı parça) oy sayısı
    base_median: int  # önceki güncel oyların alt medyanı
    base_mean: float


@dataclass
class PredictionStat:
    n: int = 0
    mae: float | None = None
    mae_median: float | None = None  # taban çizgisi: hep alt medyan
    mae_mean: float | None = None  # taban çizgisi: hep ortalama
    seed_n: int = 0
    seed_mae: float | None = None
    nonseed_n: int = 0
    nonseed_mae: float | None = None
    loo_n: int = 0
    loo_mae: float | None = None  # sanatçı-LOO ablasyonu
    small_n: int = 0  # n_votes < quantile_min (varsayılan kesimler)
    small_mae: float | None = None
    large_n: int = 0  # n_votes >= quantile_min (empirik kesimler)
    large_mae: float | None = None
    no_prediction: int = 0  # eşlenmemiş sanatçı / hard-avoid / skor ya da tohum yok
    graph_missing: bool = False


def _mae(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def prediction_errors(steps: Iterable[PredStep], quantile_min: int = 0) -> PredictionStat | None:
    """Tahmin hatası (MAE, kademe) ve taban çizgileri; tahmin üretilen adım yoksa None."""
    steps = list(steps)
    done = [x for x in steps if x.predicted is not None]
    if not done:
        return None

    def err(x: PredStep) -> float:
        return abs(x.actual - x.predicted)  # type: ignore[operator]

    seed = [err(x) for x in done if x.seed]
    non = [err(x) for x in done if not x.seed]
    loo = [abs(x.actual - x.artist_loo) for x in done if x.artist_loo is not None]
    small = [err(x) for x in done if x.n_votes < quantile_min]
    large = [err(x) for x in done if x.n_votes >= quantile_min]
    return PredictionStat(
        n=len(done),
        mae=_mae([err(x) for x in done]),
        mae_median=_mae([abs(x.actual - x.base_median) for x in done]),
        mae_mean=_mae([abs(x.actual - x.base_mean) for x in done]),
        seed_n=len(seed), seed_mae=_mae(seed),
        nonseed_n=len(non), nonseed_mae=_mae(non),
        loo_n=len(loo), loo_mae=_mae(loo),
        small_n=len(small), small_mae=_mae(small),
        large_n=len(large), large_mae=_mae(large),
        no_prediction=len(steps) - len(done),
    )


def _f(x: float | None) -> str:
    return "—" if x is None else f"{x:.2f}"


def format_prediction(st: PredictionStat, min_sample: int) -> list[str]:
    head = "Tahmin doğruluğu (yeniden oynatma, iyimser: taze profil; hedef MAE <= 1.2 kademe)"
    if st.graph_missing:
        return [head, "  graf yok"]
    if st.n < min_sample:
        return [head, f"  yetersiz veri (n={st.n}, tahminsiz {st.no_prediction})"]
    return [
        head,
        f"  MAE {_f(st.mae)} (n={st.n}, tahminsiz {st.no_prediction}); "
        f"taban: alt medyan {_f(st.mae_median)}, ortalama {_f(st.mae_mean)}",
        f"  tohum sanatçı {_f(st.seed_mae)} (n={st.seed_n}); "
        f"tohum değil {_f(st.nonseed_mae)} (n={st.nonseed_n}); "
        f"sanatçı-LOO {_f(st.loo_mae)} (n={st.loo_n})",
        f"  varsayılan kesim (az oy) {_f(st.small_mae)} (n={st.small_n}); "
        f"empirik kesim {_f(st.large_mae)} (n={st.large_n})",
    ]


@dataclass(frozen=True)
class SourcedVote:
    id: int
    artist_id: int
    vote: int
    created_at: datetime
    source: str | None


DISCOVERY_SOURCES = frozenset({"suggested", "probe", "joker"})
CorrStat = tuple[float | None, int]  # (Spearman, n)
DedupStat = tuple[float | None, int, float | None, float | None]  # (ρ, sanatçı sayısı, alt, üst)
BOOTSTRAP_N = 500  # tanı ölçümü sabiti (algoritma parametresi değil)
BOOTSTRAP_SEED = 0


@dataclass
class Diagnosis:
    """Skor ↔ sonraki oy ters ilişkisinin üç hipotezini ayıran salt okunur kırılım."""

    by_source: dict[str, CorrStat] = field(default_factory=dict)  # son oyun kaynak sınıfı
    score_degree: CorrStat = (None, 0)  # skor ↔ sanatçının gelen kenar sayısı
    degree_vote: CorrStat = (None, 0)  # gelen kenar sayısı ↔ sonraki oy
    low_degree: CorrStat = (None, 0)  # skor ↔ oy, gelen kenar <= medyan
    high_degree: CorrStat = (None, 0)  # skor ↔ oy, gelen kenar > medyan
    degree_median: float | None = None
    voted_top: tuple[int, int] = (0, 0)  # skoru üst yarıdaki öğelerde (oylanan, toplam)
    voted_bottom: tuple[int, int] = (0, 0)
    # grup (tümü + slot) -> sanatçı bazında tekilleştirilmiş ρ ve küme bootstrap %95 aralığı
    dedup: dict[str, DedupStat] = field(default_factory=dict)


def _source_class(source: str | None) -> str:
    if source is None:
        return "bilinmeyen"
    return "keşif" if source in DISCOVERY_SOURCES else "kütüphane"


def _corr(rows: list[tuple[float, float]]) -> CorrStat:
    return spearman([a for a, _ in rows], [b for _, b in rows]), len(rows)


def dedup_corr(
    by_artist: Mapping[int, list[tuple[float, float]]],
    boot: int = BOOTSTRAP_N,
    seed: int = BOOTSTRAP_SEED,
) -> DedupStat:
    """Her sanatçı tek gözlem (skor ve oy ortalaması): aynı sanatçının çok listede tekrarı
    bağımsız örnek sayılmaz. Aralık: sanatçı kümeleri üzerinde yeniden örnekleme (tohumlu)."""
    pts = [
        (sum(a for a, _ in v) / len(v), sum(b for _, b in v) / len(v)) for v in by_artist.values()
    ]
    rho, n = _corr(pts)
    if n < 3 or rho is None:
        return rho, n, None, None
    rng = random.Random(seed)
    draws = []
    for _ in range(boot):
        r = _corr([pts[rng.randrange(n)] for _ in range(n)])[0]
        if r is not None:
            draws.append(r)
    if not draws:
        return rho, n, None, None
    draws.sort()
    return rho, n, draws[int(0.025 * (len(draws) - 1))], draws[int(0.975 * (len(draws) - 1))]


def diagnose_score(
    items: Iterable[EvalItem], votes: Iterable[SourcedVote], degree: Mapping[int, int]
) -> Diagnosis:
    """`degree`: sanatçının ARTIST_EDGE'deki GELEN kenar sayısı (hub ölçüsü; giden kenar
    kaynak başına ~20'ye kırpıldığı için ayırt edici değildir). Fresh slotu dışarıda."""
    by_artist: dict[int, list[SourcedVote]] = {}
    for v in sorted(votes, key=lambda v: v.id):
        by_artist.setdefault(v.artist_id, []).append(v)
    rows: list[tuple[float, float, str, int]] = []  # skor, oy, kaynak sınıfı, derece
    exposure: list[tuple[float, bool]] = []
    groups: dict[str, dict[int, list[tuple[float, float]]]] = {}
    for it in items:
        if it.slot == "fresh":
            continue
        later = [v for v in by_artist.get(it.artist_id, []) if v.created_at > it.list_created_at]
        exposure.append((it.score, bool(later)))
        if later:
            last = later[-1]
            deg = degree.get(it.artist_id, 0)
            rows.append((it.score, float(last.vote), _source_class(last.source), deg))
            for g in ("tümü", it.slot):
                groups.setdefault(g, {}).setdefault(it.artist_id, []).append(
                    (it.score, float(last.vote))
                )
    d = Diagnosis()
    for g in ("tümü", "familiar", "unheard", "explore"):
        if g in groups:
            d.dedup[g] = dedup_corr(groups[g])
    for cls in ("keşif", "kütüphane", "bilinmeyen"):
        sub = [(s, v) for s, v, c, _ in rows if c == cls]
        if sub:
            d.by_source[cls] = _corr(sub)
    d.score_degree = _corr([(s, float(g)) for s, _, _, g in rows])
    d.degree_vote = _corr([(float(g), v) for _, v, _, g in rows])
    if rows:
        ds = sorted(g for *_, g in rows)
        med = (ds[(len(ds) - 1) // 2] + ds[len(ds) // 2]) / 2
        d.degree_median = med
        d.low_degree = _corr([(s, v) for s, v, _, g in rows if g <= med])
        d.high_degree = _corr([(s, v) for s, v, _, g in rows if g > med])
    exposure.sort(key=lambda e: e[0])
    half = len(exposure) // 2
    bottom, top = exposure[:half], exposure[half:]
    d.voted_bottom = (sum(1 for _, v in bottom if v), len(bottom))
    d.voted_top = (sum(1 for _, v in top if v), len(top))
    return d


def format_diagnosis(d: Diagnosis, min_sample: int) -> list[str]:
    def c(stat: CorrStat) -> str:
        rho, n = stat
        warn = " (yetersiz veri)" if n < min_sample else ""
        return f"ρ {'—' if rho is None else f'{rho:+.2f}'} (n={n}){warn}"

    lines = ["Skor ↔ oy tanısı (fresh hariç, salt okunur):"]
    for cls, stat in d.by_source.items():
        lines.append(f"  son oyun kaynağı {cls:<10} {c(stat)}")
    lines.append(f"  skor ↔ gelen kenar sayısı (hub) {c(d.score_degree)}")
    lines.append(f"  gelen kenar sayısı ↔ oy {c(d.degree_vote)}")
    med = "—" if d.degree_median is None else f"{d.degree_median:g}"
    lines.append(f"  skor ↔ oy, düşük derece (<= {med}) {c(d.low_degree)}")
    lines.append(f"  skor ↔ oy, yüksek derece (> {med}) {c(d.high_degree)}")
    for g, (rho, n, lo, hi) in d.dedup.items():
        ci = "" if lo is None or hi is None else f" %95 aralık [{lo:+.2f}, {hi:+.2f}]"
        warn = " (yetersiz veri)" if n < min_sample else ""
        txt = "—" if rho is None else f"{rho:+.2f}"
        lines.append(
            f"  tekilleştirilmiş (sanatçı başına 1) {g:<8} ρ {txt} (n={n} sanatçı){ci}{warn}"
        )
    (tv, tn), (bv, bn) = d.voted_top, d.voted_bottom
    lines.append(
        f"  liste sonrası oylanma payı: skor üst yarı {_pct(tv / tn if tn else None)} "
        f"({tv}/{tn}), alt yarı {_pct(bv / bn if bn else None)} ({bv}/{bn})"
    )
    return lines
