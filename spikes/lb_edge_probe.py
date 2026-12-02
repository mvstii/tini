"""Last.fm yedek spike'ı: ListenBrainz komşuluk verisi tek başına yeterli mi? (SALT OKUNUR)

Paylaşılan `artist_edge` tablosunu kaynak başına ölçer; kişisel veri okumaz, yalnız özet basar.
Ölçüler:
  1. Kaynak başına, çıkan kenarı olan sanatçı sayısı ve komşu sayısı dağılımı (>=10 komşulu pay).
  2. Hem ListenBrainz hem Last.fm kenarı olan sanatçılarda top-20 komşu Jaccard medyanı.
Eşik (KESIF_OTURUM, 2 Aralık): ListenBrainz ile bağlantıların %60'ında >=10 komşu ve
medyan top-20 Jaccard >=0.20 ise Last.fm yedeği gereksizdir.

Çalıştırma (veritabanı bağlantısı backend ortamından gelir, oturum salt okunur zorlanır):
  PGOPTIONS="-c default_transaction_read_only=on" python spikes/lb_edge_probe.py
"""
import statistics
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from sqlalchemy import text  # noqa: E402

from app.db import make_engine  # noqa: E402

MIN_NEIGHBOURS = 10
TOP_N = 20
SHARE_GATE = 0.60
JACCARD_GATE = 0.20


def main() -> int:
    engine = make_engine()
    with engine.connect() as conn:
        ro = conn.execute(text("SHOW transaction_read_only")).scalar()
        if ro != "on":
            print("Oturum salt okunur değil; PGOPTIONS ayarını ver. Çıkılıyor.")
            return 2
        sources = conn.execute(
            text("SELECT source, count(*) FROM artist_edge GROUP BY source ORDER BY 2 DESC")
        ).all()
        print("Kaynak başına kenar sayısı:", {s: n for s, n in sources})
        rows = conn.execute(
            text("SELECT source, src, dst, weight FROM artist_edge")
        ).all()
    nbrs: dict[str, dict[int, list[tuple[float, int]]]] = defaultdict(lambda: defaultdict(list))
    for source, src, dst, weight in rows:
        nbrs[source][src].append((weight, dst))
    for source, by_src in nbrs.items():
        counts = [len(v) for v in by_src.values()]
        share = sum(1 for c in counts if c >= MIN_NEIGHBOURS) / len(counts)
        print(
            f"{source}: kaynak sanatçı {len(counts)}, komşu medyan "
            f"{statistics.median(counts):.0f}, >={MIN_NEIGHBOURS} komşulu pay {share:.1%}"
        )
    lb = next((k for k in nbrs if "listenbrainz" in k.lower() or k.lower() == "lb"), None)
    fm = next((k for k in nbrs if "last" in k.lower()), None)
    if lb is None:
        print("ListenBrainz kaynağı bulunamadı; kaynak adları yukarıda.")
        return 1
    lb_share = sum(1 for v in nbrs[lb].values() if len(v) >= MIN_NEIGHBOURS) / len(nbrs[lb])
    print(f"KAPI 1 ({lb} pay >= {SHARE_GATE:.0%}): {'GEÇTİ' if lb_share >= SHARE_GATE else 'KALDI'}"
          f" ({lb_share:.1%})")
    if fm is None:
        print("Last.fm kenarı yok; Jaccard ölçülemedi.")
        return 0
    jac = []
    for a in set(nbrs[lb]) & set(nbrs[fm]):
        top_lb = {d for _, d in sorted(nbrs[lb][a], reverse=True)[:TOP_N]}
        top_fm = {d for _, d in sorted(nbrs[fm][a], reverse=True)[:TOP_N]}
        union = top_lb | top_fm
        if union:
            jac.append(len(top_lb & top_fm) / len(union))
    if not jac:
        print("Ortak sanatçı yok; Jaccard ölçülemedi.")
        return 0
    med = statistics.median(jac)
    print(f"Ortak sanatçı {len(jac)}, medyan top-{TOP_N} Jaccard {med:.3f}")
    print(f"KAPI 2 (Jaccard >= {JACCARD_GATE}): {'GEÇTİ' if med >= JACCARD_GATE else 'KALDI'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
