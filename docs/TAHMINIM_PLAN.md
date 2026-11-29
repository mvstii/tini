# "Tahminim" Planı (oy sonrası tahmin gösterimi)

Karar (29 Kasım 2026, geliştirici): tahmin yalnızca oydan SONRA gösterilir (çapalama olmasın). Plan architect-planner çıktısıdır.

## Hedef
Kullanıcı bir şarkıyı 1-6 ile oyladıktan sonra "Tahminim: X · …, senin oyun: Y · …" gösterilir. Tahmin, oy yazılmadan önceki profilden hesaplanır.

## Varsayımlar
- Tahmin sanatçı düzeyindedir (profil ve PPR sanatçı grafı üzerinde çalışır).
- "Oy öncesi profil" = son TasteProfile anlık görüntüsü (`profile/suggest.py:51-57`). `cast_vote` profili yeniden kurmuyor (`profile/api.py`), bu yüzden anlık görüntüde bu oy olamaz.
- Parçanın önceki oyu varsa (oy değişikliği/geri alma) tahmin `null` döner.
- v1'de tahmin kalıcı saklanmaz (şema değişikliği yok); Spotify verisi içermez.

## Hesap
Sanatçının `artist_scores` skorunun mid-rank persentili (`profile/active.py:20-26`'daki `uncertainty` ile aynı p), yapılandırmadaki kesim noktalarıyla 1-6'ya eşlenir. PPR, mevcut `_cached_scores` önbelleğinden (`active_service.py`) gelir. Saf fonksiyon: `predict_vote(score, ref_sorted, cutpoints) -> int | None` (sonuç = 1 + p'den küçük kesim noktası sayısı).

## Hedefler
- `backend/app/config.py` `ProfileSettings`: `prediction_cutpoints` (1/6…5/6), `prediction_min_votes` (10), `prediction_algo_version="predict-1"`. Kodda sabit yok.
- `backend/app/profile/active.py`: `predict_vote`. `active_service.py`: `predicted_vote(db, user_id, track_id, ...)`; sanatçı `coalesce(Track.artist_id, UserTrackArtist.artist_id)` ile (`jobs/evaluate.py` deseni).
- `backend/app/profile/api.py` `cast_vote`: tahmin `db.add(ev)` ÖNCESİNDE hesaplanır; yanıta `predicted: int|null` ve `prediction_algo_version` eklenir (id/track/vote aynı). Hata → `null` + log; oy yazımı asla başarısız olmaz.
- Mobil: `api.dart` `castVote` → `Future<int?>` (alan yoksa/geçersizse null); `rating_screen.dart` oy başarılıysa ve predicted != null ise SnackBar (geri alma yolunda yok); `strings.dart` `predictionMine`, `predictionResult(p, v)` (etiketler `TiniStrings.voteLabels`). `PredictionPill` zaten var, v1'de kullanılmaz.

## Uç durumlar → `null`
Profil/grafik yok, sanatçı eşlenmemiş ya da grafta değil, skor yok (0 skor artist_scores'ta yoktur), oy sayısı `prediction_min_votes` altı, parçanın önceki oyu var, hesaplama hatası.

## Maliyet
~4 ek okuma (profil, sanatçı, sayım, GraphSnapshot sürümü). `POST /votes` için sorgu tavanı testi yok; yenisi eklenir (az/çok oy için aynı tavan).

## Testler
1. `predict_vote`: sınırlar (p=0→1, p=1→6, kesim noktası eşitliği), boş referans, None skor, determinizm.
2. API: ilk oyda predicted 1-6; tahmin oy öncesi profilden. Önceki oy / profil yok / eşik altı → null.
3. `POST /votes` sorgu tavanı testi.
4. Mobil: `castVote` alan yokken null; predicted varken SnackBar metni; null iken SnackBar yok.

## Riskler / kapsam dışı
- Süreç açılışında `get_matrix` matrisi senkron kurar; ilk oy yavaşlayabilir (ölçülmeli).
- Eşit bantlı persentil kalibre değildir; oy dağılımı çarpıksa MAE büyür (ROADMAP hedefi ≤ 1.2).
- Kapsam dışı: tahminin `VoteEvent`'e yazılması (şema, onay ister), kişisel kalibrasyon, Keşfet/Parçalar'da gösterim, oy öncesi gösterim.
