import 'dart:async';
import 'dart:convert';
import 'dart:io' show SocketException;
import 'dart:typed_data';

import 'package:flutter/foundation.dart' show kReleaseMode;
import 'package:flutter/material.dart' show ThemeMode, ValueNotifier;
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:http/http.dart' as http;

import 'vote_outbox.dart';

/// Emülatörde 10.0.2.2 ana makineyi gösterir. Kapalı test APK'sı tünel adresiyle derlenir:
/// `--dart-define=API_BASE=https://<alan-adı>` (docs/DAGITIM.md).
/// Yayın (release) derlemesinde `--dart-define` unutulursa canlı sunucuya düşer; geliştirmede emülatör.
const apiBase = String.fromEnvironment(
  'API_BASE',
  defaultValue: kReleaseMode ? 'https://tini-74he.onrender.com' : 'http://10.0.2.2:8000',
);

/// Yayın derlemesinde şifresiz (http) adres yanlış derleme demektir; sebebi gizlemeden bildirilir.
String? apiBaseProblem(String base, {required bool release}) {
  if (release && !base.startsWith('https://')) {
    return 'Uygulama yanlış sunucu adresiyle derlenmiş (https gerekli)';
  }
  return null;
}

/// Geri bildirimle sunucuya gönderilir; derlemede `--dart-define=APP_VERSION=...` ile verilir.
const appVersion = String.fromEnvironment('APP_VERSION', defaultValue: '1.0.0');

/// Render ücretsiz katmanı soğuk başlangıçta ~40 sn sürebilir (ölçüm: 38 sn); pay bırakılır,
/// bundan uzun süren istek hataya çevrilir.
const requestTimeout = Duration(seconds: 60);

/// Zaman aşımı ya da bu durum kodlarından sonra GET isteği bir kez yeniden denenir.
const _retryStatuses = {429, 502, 503, 504};
/// Testlerde kısaltılabilsin diye değişkendir.
Duration getRetryDelay = const Duration(seconds: 2);

/// Sunucu `Retry-After` ile bundan uzun beklememizi isterse GET yeniden denenmez.
const _maxRetryAfter = Duration(seconds: 10);

/// `Retry-After` (saniye); yoksa ya da geçersizse null.
Duration? _retryAfter(http.BaseResponse res) {
  final s = int.tryParse(res.headers['retry-after']?.trim() ?? '');
  return s == null || s < 0 ? null : Duration(seconds: s);
}

/// Fotoğraf yükleme/indirme (≤256 KB) için biraz daha geniş süre.
const photoTimeout = Duration(seconds: 60);

/// Kuyruk isteği kısa sürede dönmeli (hızlı yol); uzun sürerse denetleyici sessizce yeniden dener.
const queueTimeout = Duration(seconds: 15);

/// Bir istek bu kadar sürerse "sunucu uyanıyor" ipucu çıkar.
const slowRequestHint = Duration(seconds: 8);

/// Şu an [slowRequestHint]'ten uzun süredir bekleyen istek sayısı (0 ise ipucu gizli).
final slowRequests = ValueNotifier<int>(0);

/// Hatanın türü: istemci geri çekilme ve durum kararını buna göre verir.
enum ApiFailure { timeout, offline, server, client }

/// Gövdesinde okunur `detail` olmayan hata yanıtları için kullanıcıya dönük cümle.
String friendlyStatus(int status) {
  if (status == 429) return 'Çok hızlı gidiyoruz, biraz bekleyip tekrar dene';
  if (status == 422) return 'Gönderilen bilgi geçerli değil, kontrol edip tekrar dene';
  if (status >= 500) return 'Sunucu geçici olarak hazır değil, biraz sonra tekrar dene';
  return 'Hata $status';
}

class ApiException implements Exception {
  ApiException(this.status, this.message, {ApiFailure? kind, this.retryAfter})
      : kind = kind ?? (status >= 500 ? ApiFailure.server : ApiFailure.client);
  final int status;
  final String message;
  final ApiFailure kind;

  /// Yanıtın `Retry-After` süresi (yoksa null).
  final Duration? retryAfter;
  @override
  String toString() => message;
}

class Connection {
  Connection(this.service, this.externalUserId);
  final String service;
  final String externalUserId;
}

class ImportResult {
  ImportResult(this.imported, this.skipped);
  final int imported;
  final int skipped;
}

class QueueItem {
  QueueItem(this.track, this.title, this.artists,
      [this.image, this.liked = false, this.source, this.reasonSeed, this.coverageSub]);
  final int track;
  final String title;
  final List<String> artists;

  /// Sunucu önerisi ise "suggested"; kütüphane parçalarında null (rozet gösterilmez).
  /// Oy ve "Dinlemedim" isteğine `sourceLabel` olarak eklenir (null = kütüphane).
  final String? source;

  /// Öneri gerekçesinin ana çapası (sanatçı adı); yoksa null.
  final String? reasonSeed;

  /// Sonda/joker kartının kapsama gerekçesindeki alt tür anahtarı ("classic_rock"); yoksa null.
  final String? coverageSub;

  /// Keşif kartı mı (tür omurgasından gelen sonda ya da joker)?
  bool get isDiscovery => source == 'probe' || source == 'joker';

  /// Sunucuya bildirilen kart kaynağı: library | suggested | probe | joker.
  String get sourceLabel => source ?? 'library';

  /// Albüm kapağı URL'si (yoksa null); sunucu kullanıcıya özel önbellekten verir.
  final String? image;

  /// Beğeni (kalp) durumu; oy değildir, profili etkilemez. Kart üzerinde yerelde değişir.
  bool liked;

  String get artistLine => artists.join(', ');
}

/// Arama / "Sonra dinle" satırı; başlık servis önbelleği doluysa gelir.
class TrackCard {
  TrackCard(this.track, this.title, this.artists, [this.image, this.liked = false]);
  final int track;
  final String? title;
  final List<String> artists;
  final String? image;
  bool liked;

  String get artistLine => artists.join(', ');
}

class TrackComment {
  TrackComment(this.id, this.author, this.body, this.createdAt, this.edited, this.mine);
  final int id;
  final String author;
  final String body;
  final DateTime createdAt;
  final bool edited;
  final bool mine;
}

class VoteQueue {
  VoteQueue(this.remaining, this.stale, this.items);
  final int remaining;
  final int stale;
  final List<QueueItem> items;
}

class Reason {
  Reason(this.seedId, this.seedName, this.share, this.isAnchor);
  final int seedId;
  final String seedName;
  final double share;
  final bool isAnchor;
}

class HistoryItem {
  HistoryItem(this.track, this.vote, this.title, this.artists, [this.image]);
  final int track;
  final int vote;
  final String? title;
  final List<String> artists;

  /// Önbellekteki kapak URL'si; yoksa boyalı yer tutucu çizilir.
  final String? image;
}

/// Zevk profilinin arayüzün kullandığı özeti. Mod adları/etiketleri sunucudan gelir; eski
/// sunucu ya da etiketsiz küme için ad null kalır ve arayüz "Mod N" gösterir.
class TasteProfile {
  const TasteProfile({
    required this.voteCount,
    required this.clusterWeights,
    required this.avoidCount,
    required this.hardAvoidCount,
    this.clusterNames = const [],
    this.clusterTags = const [],
    this.version,
    this.createdAt,
  });

  /// Profil anlık görüntüsünün sürüm numarası ve üretim zamanı (sunucu vermezse null).
  final int? version;
  final DateTime? createdAt;
  final int voteCount;
  final List<double> clusterWeights;
  final List<String?> clusterNames;
  final List<List<String>> clusterTags;
  final int avoidCount;
  final int hardAvoidCount;
}

class ExportResult {
  ExportResult(this.added, this.skippedNames);
  final int added;
  final List<String> skippedNames;
  int get skipped => skippedNames.length;
}

class DailySong {
  DailySong(
      {required this.listId, required this.entry, required this.artists, this.image, this.track});
  final int listId;

  /// Parça kimliği; yalnızca parçası çözülmüş öğelerde var (yoksa oy verilemez).
  final int? track;
  final ListEntry entry;
  final List<String> artists;
  final String? image;
}

class ListEntry {
  ListEntry(this.position, this.name, this.title, this.reasons,
      {this.release, this.artistId, this.artistImage, this.image});
  final int position;

  /// Sanatçı kimliği ve (varsa) önbellekteki portre URL'si; fotoğraf sonradan doldurulabilir.
  final int? artistId;
  final String? artistImage;

  /// Parça kapağı (kullanıcı önbelleği) ya da yayın kapağı; yoksa sanatçı portresi kullanılır.
  final String? image;
  final String name;
  final String? title;
  final List<Reason> reasons;

  /// Yalnızca Taze liste öğelerinde: albüm düzeyinde yayın.
  final ReleaseInfo? release;

  /// Yayın öğeleri "yeni" yuvasıdır; diğerleri keşif.
  String get slot => release != null ? 'yeni' : 'keşif';
}

class ReleaseInfo {
  ReleaseInfo(this.title, this.type, this.released);
  final String title;
  final String type;
  final String released;
}

class NewTrack {
  NewTrack(this.deezerId, this.title, this.artist, this.release, this.released,
      {this.cover, this.artistId});
  final String? cover;
  final int? artistId;
  final int deezerId;
  final String title;
  final String artist;
  final String release;
  final String released;
}

class NewRelease {
  NewRelease(this.title, this.type, this.released, this.artist, this.follow,
      {this.cover, this.artistId});
  final String? cover;
  final int? artistId;
  final String title;
  final String type;
  final String released;
  final String artist;
  final String follow; // 'auto' | 'manual'
}

class DiscoveryList {
  DiscoveryList(this.id, this.items);
  final int id;
  final List<ListEntry> items;
}

class Api {
  Api({http.Client? client, FlutterSecureStorage? storage})
      : _http = client ?? http.Client(),
        _storage = storage ?? const FlutterSecureStorage();

  static const _key = 'session';
  final http.Client _http;
  final FlutterSecureStorage _storage;
  String? _session;

  /// Kalıcı oy giden kutusu: tek örnek, sahibi Api (ekranlar paylaşır).
  late final VoteOutbox outbox = VoteOutbox(
    store: _SecureOutboxStore(_storage),
    backend: _ApiOutboxBackend(this),
  );

  /// Oturum sunucuca reddedilince (401) yerel oturum silindikten sonra çağrılır; tek merkez.
  void Function()? onUnauthorized;

  bool get loggedIn => _session != null;

  /// Anahtar deposu bozulduysa (yedekten dönme, Keystore sıfırlanması) açılış takılmasın:
  /// oturum yok sayılır, bozuk girdi silinir ve kullanıcı giriş ekranına düşer.
  Future<void> restore() async {
    try {
      _session = await _storage.read(key: _key);
    } catch (_) {
      _session = null;
      try {
        await _storage.delete(key: _key);
      } catch (_) {}
    }
  }

  /// Açılışta sessizce `/health` çağırır: sunucu uykudaysa kullanıcı giriş yaparken uyanır.
  /// Hata yok sayılır; ipucu şeridi için yavaş istek sayacı zaten çalışır.
  Future<void> warmUp() async {
    try {
      await health();
    } catch (_) {}
  }

  static const _themeKey = 'theme';

  /// Kayıtlı tema tercihi; yoksa ya da okunamazsa sistemi izler.
  Future<ThemeMode> loadTheme() async {
    try {
      final v = await _storage.read(key: _themeKey);
      return ThemeMode.values.firstWhere((m) => m.name == v, orElse: () => ThemeMode.system);
    } catch (_) {
      return ThemeMode.system;
    }
  }

  Future<void> saveTheme(ThemeMode mode) async {
    try {
      await _storage.write(key: _themeKey, value: mode.name);
    } catch (_) {
      // Tercih saklanamazsa bu oturumda geçerli kalır.
    }
  }

  static const _introKey = 'intro_seen';

  /// İlk açılış eğitimi görüldü mü; okunamazsa görülmüş sayılır (eğitim tekrar tekrar çıkmasın).
  Future<bool> loadIntroSeen() async {
    try {
      return await _storage.read(key: _introKey) == '1';
    } catch (_) {
      return true;
    }
  }

  Future<void> saveIntroSeen() async {
    try {
      await _storage.write(key: _introKey, value: '1');
    } catch (_) {
      // Saklanamazsa eğitim bir sonraki açılışta yeniden gösterilir.
    }
  }

  Future<void> register(String email, String password) => _auth('register', email, password);

  Future<void> login(String email, String password) => _auth('login', email, password);

  Future<void> _auth(String path, String email, String password) async {
    final body = await _send('POST', '/auth/$path', {'email': email, 'password': password});
    _session = body['token'] as String;
    await _storage.write(key: _key, value: _session);
    // Farklı hesapla girişte önceki hesabın bekleyen oyları atılır.
    await outbox.setOwner(email.trim().toLowerCase());
  }

  Future<void> logout() async {
    try {
      await _send('POST', '/auth/logout');
    } on ApiException {
      // Sunucu oturumu zaten geçersizse yerel oturum yine de silinir.
    }
    _session = null;
    await _storage.delete(key: _key);
    await outbox.clear(); // kişisel veri
  }

  /// Hesabı ve tüm kişisel veriyi siler (parola onayıyla). Yanlış parola 403 döner;
  /// yerel oturum yalnızca silme başarılıysa temizlenir.
  Future<void> deleteAccount(String password) async {
    await _send('DELETE', '/me', {'password': password});
    _session = null;
    await _storage.delete(key: _key);
    await outbox.clear();
  }

  Future<List<Connection>> connections() async {
    final body = await _send('GET', '/connections');
    return (body['_list'] as List)
        .map((e) => Connection(e['service'] as String, e['external_user_id'] as String))
        .toList();
  }

  Future<String> spotifyAuthorizeUrl() async {
    final body = await _send('POST', '/connect/spotify/start');
    return body['authorize_url'] as String;
  }

  /// Kütüphaneyi içe aktarır. Sunucu işi arka planda yürütür (202); biz durumu yoklarız, böylece
  /// uzun Spotify okumaları tek isteğin zaman aşımına takılmaz. Eski sunucu doğrudan sonuç
  /// (200) döner; o da desteklenir.
  Future<ImportResult> importLibrary({
    Duration pollInterval = const Duration(seconds: 2),
    Duration maxWait = const Duration(minutes: 3),
  }) async {
    final started = await _send('POST', '/library/import?background=true');
    if (started['imported'] is int) {
      return ImportResult(started['imported'] as int, started['skipped'] as int);
    }
    final deadline = DateTime.now().add(maxWait);
    while (DateTime.now().isBefore(deadline)) {
      await Future<void>.delayed(pollInterval);
      final st = await _send('GET', '/library/import/status');
      switch (st['status']) {
        case 'done':
          return ImportResult(st['imported'] as int, st['skipped'] as int);
        case 'error':
          final secs = st['retry_after'] as int?;
          throw ApiException(
              (st['code'] as int?) ?? 503, (st['detail'] as String?) ?? 'Kütüphane içe aktarılamadı',
              kind: ApiFailure.server, retryAfter: secs == null ? null : Duration(seconds: secs));
        case 'idle': // sunucu yeniden başladı ve işi unuttu: yeniden başlat
          await _send('POST', '/library/import?background=true');
      }
    }
    throw ApiException(503, 'Kütüphane içe aktarma uzun sürüyor, biraz sonra tekrar dene',
        kind: ApiFailure.server);
  }

  /// `recent`: istemcide zaten olan parçalar (son oylar + bekleyen kartlar, eskiden yeniye);
  /// sunucu bunları tekrar vermez ve çeşitlilik aralığını bunlarla başlatır.
  Future<VoteQueue> voteQueue({int seed = 0, int? limit, List<int> recent = const []}) async {
    final q = <String, dynamic>{
      'seed': '$seed',
      if (limit != null) 'limit': '$limit',
      if (recent.isNotEmpty) 'recent': [for (final t in recent) '$t'],
    };
    final body = await _send('GET', '/votes/queue?${Uri(queryParameters: q).query}',
        null, queueTimeout, false); // kuyruğun kendi geri çekilmesi var
    return VoteQueue(
      body['remaining'] as int,
      body['stale'] as int,
      (body['items'] as List)
          .map((e) => QueueItem(
              e['track'] as int, e['title'] as String, (e['artists'] as List).cast<String>(),
              e['image'] as String?, e['liked'] == true, e['source'] as String?,
              _reasonSeed(e['reasons']), _coverageSub(e['reasons'])))
          .toList(),
    );
  }

  static String? _coverageSub(Object? reasons) {
    if (reasons is! List) return null;
    for (final r in reasons) {
      if (r is Map && r['kind'] == 'coverage') return r['sub_genre'] as String?;
    }
    return null;
  }

  static String? _reasonSeed(Object? reasons) {
    if (reasons is! List || reasons.isEmpty) return null;
    final first = reasons.first;
    return first is Map ? first['seed_name'] as String? : null;
  }

  /// Sunucu ısınma kontrolü (Render soğuk başlangıcı); başarılıysa true.
  Future<bool> health() async {
    await _send('GET', '/health', null, requestTimeout);
    return true;
  }

  /// Oy silinmez; her çağrı yeni bir olaydır. `source`: kuyruk kartının kaynağı (kalite ölçümü).
  /// Döner: sunucunun `predicted` alanı (kullanıcının tahmini); yoksa/geçersizse null.
  Future<int?> castVote(int track, int vote,
      {String? source, String? clientEventId}) async {
    final body = await _send('POST', '/votes', {
      'track': track,
      'vote': vote,
      'source': ?source,
      'client_event_id': ?clientEventId,
    });
    final p = body['predicted'];
    return p is int ? p : null;
  }

  /// "Sonra dinle" listesine ekler / çıkarır (oy değildir).
  Future<void> addLater(int track) => _send('POST', '/later', {'track': track});

  Future<void> removeLater(int track) => _send('DELETE', '/later/$track');

  Future<List<TrackCard>> laterList() async {
    final body = await _send('GET', '/later');
    return _cards(body['items'] as List);
  }

  /// Beğeni (kalp): yer imidir, oy değildir.
  Future<void> addLike(int track) => _send('POST', '/likes', {'track': track});

  Future<void> removeLike(int track) => _send('DELETE', '/likes/$track');

  Future<List<TrackCard>> likesList() async {
    final body = await _send('GET', '/likes');
    return _cards(body['items'] as List);
  }

  /// Listeyi kullanıcının servisinde özel çalma listesi olarak yazar.
  Future<({int added, int skipped})> exportLater({String service = 'spotify'}) async {
    final body = await _send('POST', '/later/export/$service');
    return (added: body['added'] as int, skipped: (body['skipped'] as List).length);
  }

  /// Servis aramasından parçalar (en çok 10).
  Future<List<TrackCard>> searchTracks(String q) async {
    final body = await _send('GET', '/search?${Uri(queryParameters: {'q': q}).query}');
    return _cards(body['items'] as List);
  }

  List<TrackCard> _cards(List items) => items
      .map((e) => TrackCard(e['track'] as int, e['title'] as String?,
          ((e['artists'] as List?) ?? const []).cast<String>(), e['image'] as String?,
          e['liked'] == true))
      .toList();

  Future<({TrackCard track, List<TrackComment> items})> comments(int track) async {
    final body = await _send('GET', '/tracks/$track/comments');
    return (
      track: _cards([body['track']]).first,
      items: (body['items'] as List)
          .map((e) => TrackComment(e['id'] as int, e['author'] as String, e['body'] as String,
              DateTime.parse(e['created_at'] as String), e['edited_at'] != null,
              e['mine'] as bool))
          .toList(),
    );
  }

  Future<void> addComment(int track, String body) =>
      _send('POST', '/tracks/$track/comments', {'body': body});

  Future<void> editComment(int id, String body) => _send('PATCH', '/comments/$id', {'body': body});

  Future<void> deleteComment(int id) => _send('DELETE', '/comments/$id');

  /// Sola kaydırma: Unheard olayı yazar (silinmez; 3 sunumda oy gelmezse zayıf negatif olur).
  Future<void> markUnheard(int track, {String? source, String? clientEventId}) =>
      _send('POST', '/votes/unheard',
          {'track': track, 'source': ?source, 'client_event_id': ?clientEventId});

  /// Kullanıcının parçadaki güncel oyu (yoksa null); giden kutusu mutabakatı için.
  Future<int?> currentVote(int track) async {
    final body = await _send('GET', '/votes/current');
    for (final v in (body['votes'] as List?) ?? const []) {
      if (v is Map && v['track'] == track) return v['vote'] as int?;
    }
    return null;
  }

  Future<int> voteTotal() async {
    final body = await _send('GET', '/votes/history?limit=1');
    return body['total'] as int;
  }

  /// Uygulama içi geri bildirim: kind = bug | idea | other.
  Future<void> sendFeedback(String kind, String screen, String message) => _send('POST', '/feedback',
      {'kind': kind, 'screen': screen, 'app_version': appVersion, 'message': message});

  Future<void> rebuildProfile() => _send('POST', '/profile/rebuild');

  /// Son zevk profili; henüz üretilmediyse (404) null. Sunucu yalnızca kimlik ve ağırlık verir.
  Future<TasteProfile?> tasteProfile() async {
    try {
      final b = await _send('GET', '/profile');
      final clusters = (b['clusters'] as List?) ?? const [];
      final avoid = (b['avoid'] as List?) ?? const [];
      return TasteProfile(
        voteCount: (b['vote_count'] as num?)?.toInt() ?? 0,
        clusterWeights: [
          for (final c in clusters) ((c as Map)['weight'] as num?)?.toDouble() ?? 0.0,
        ],
        clusterNames: [
          for (final c in clusters)
            switch ((c as Map)['name']) {
              final String n when n.isNotEmpty => n,
              _ => null,
            },
        ],
        clusterTags: [
          for (final c in clusters)
            [
              for (final t in ((c as Map)['tags'] as List?) ?? const [])
                if (t is String) t,
            ],
        ],
        avoidCount: avoid.length,
        hardAvoidCount: avoid.where((a) => (a as Map)['hard'] == true).length,
        version: (b['version'] as num?)?.toInt(),
        createdAt: switch (b['created_at']) {
          final String s => DateTime.tryParse(s),
          _ => null,
        },
      );
    } on ApiException catch (e) {
      if (e.status == 404) return null;
      rethrow;
    }
  }

  /// Oy geçmişi: parça başına güncel oy, yeniden eskiye.
  Future<List<HistoryItem>> voteHistory({int limit = 200}) async =>
      (await voteSummary(limit: limit)).items;

  /// Toplam güncel oy sayısı + geçmiş (en yeni [limit] parça).
  Future<({int total, List<HistoryItem> items})> voteSummary({int limit = 200}) async {
    final body = await _send('GET', '/votes/history?limit=$limit');
    final items = (body['items'] as List)
        .map((e) => HistoryItem(e['track'] as int, e['vote'] as int, e['title'] as String?,
            ((e['artists'] as List?) ?? const []).cast<String>(), e['image'] as String?))
        .toList();
    return (total: body['total'] as int, items: items);
  }

  /// Listeyi servise özel çalma listesi olarak yazar; atlanan öğe sayısını döndürür.
  Future<ExportResult> exportList(int listId, {String service = 'spotify'}) async {
    final body = await _send('POST', '/lists/$listId/export/$service');
    final skipped = body['skipped'] as List;
    final names = (body['skipped_names'] as List?)?.cast<String>() ?? const <String>[];
    // Eski sunucu adları göndermezse sayı korunur.
    return ExportResult(
      body['added'] as int,
      names.length == skipped.length ? names : List<String>.filled(skipped.length, ''),
    );
  }

  /// Sanatçı portreleri (sunucu eksikleri doldurur). `pending` > 0 ise tekrar sorulmalı.
  Future<({Map<int, String?> images, int pending})> artistImages(List<int> ids) async {
    if (ids.isEmpty) return (images: <int, String?>{}, pending: 0);
    final body = await _send('GET', '/artists/images?ids=${ids.join(',')}');
    final raw = (body['images'] as Map).cast<String, dynamic>();
    return (
      images: {for (final e in raw.entries) int.parse(e.key): e.value as String?},
      pending: body['pending'] as int,
    );
  }

  /// 30 sn'lik önizleme URL'si (sunucu istek anında çözer, saklamaz); bulunamazsa null.
  Future<String?> previewUrl({int? artistId, int? trackId, int? deezerId}) async {
    final q = [
      if (artistId != null) 'artist_id=$artistId',
      if (trackId != null) 'track_id=$trackId',
      if (deezerId != null) 'deezer_id=$deezerId',
    ].join('&');
    final body = await _send('GET', '/preview?$q');
    return body['url'] as String?;
  }

  /// Sanatçı için örnek parça adı (önizleme kaynağından, saklanmaz); bulunamazsa null.
  Future<String?> previewTitle(int artistId) async {
    final body = await _send('GET', '/preview?artist_id=$artistId');
    final t = body['title'] as String?;
    return (t == null || t.isEmpty) ? null : t;
  }

  Future<DiscoveryList> generateList() => _generate('/lists/generate');

  /// Haftalık Taze liste: takip edilen sanatçıların yeni yayınları (albüm düzeyi).
  Future<DiscoveryList> generateFresh() => _generate('/lists/generate-fresh');

  /// "Yeni" akışı: takip edilen sanatçıların son yayınları, yeniden eskiye.
  Future<List<NewRelease>> newReleases() async {
    final body = await _send('GET', '/releases/new');
    return (body['items'] as List)
        .map((e) => NewRelease(e['title'] as String, e['type'] as String,
            e['released'] as String, (e['artist'] as String?) ?? '?', e['follow'] as String,
            cover: e['cover'] as String?, artistId: (e['artist_id'] as num?)?.toInt()))
        .toList();
  }

  /// "Bu hafta çıkanlar": takip edilen sanatçıların son günlerdeki yayınları, parça parça.
  Future<List<NewTrack>> newTracks() async {
    final body = await _send('GET', '/releases/new-tracks');
    return (body['items'] as List)
        .map((e) => NewTrack(e['deezer_id'] as int, e['title'] as String,
            (e['artist'] as String?) ?? '?', e['release'] as String, e['released'] as String,
            cover: e['cover'] as String?, artistId: (e['artist_id'] as num?)?.toInt()))
        .toList();
  }

  Future<DiscoveryList> _generate(String path) async {
    final body = await _send('POST', path);
    return DiscoveryList(
      body['id'] as int,
      (body['items'] as List)
          .map((e) => ListEntry(
                e['position'] as int,
                (e['name'] as String?) ?? '?',
                e['title'] as String?,
                (e['reasons'] as List)
                    .map((r) => Reason(r['seed_id'] as int, (r['seed_name'] as String?) ?? '?',
                        (r['share'] as num).toDouble(), r['is_anchor'] as bool))
                    .toList(),
                artistId: e['artist_id'] as int?,
                artistImage: e['artist_image'] as String?,
                image: (e['image'] as String?) ?? (e['release']?['cover'] as String?),
                release: e['release'] == null
                    ? null
                    : ReleaseInfo(e['release']['title'] as String, e['release']['type'] as String,
                        e['release']['released'] as String),
              ))
          .toList(),
    );
  }

  /// Gerekçe itirazı; yalnızca kayıt (algoritmaya etkisi Faz 5). seedId boşsa tüm gerekçe.
  Future<void> reasonFeedback(int listId, int position, {int? seedId}) => _send(
      'POST', '/lists/$listId/items/$position/feedback', {'kind': 'wrong_reason', 'seed_id': seedId});

  /// Öğeyi servis uygulamasında açan bağlantı (parça bulunamazsa sanatçı araması).
  Future<String> openUrl(int listId, int position) async {
    final body = await _send('GET', '/lists/$listId/items/$position/open');
    return body['url'] as String;
  }

  /// Günün şarkısı; profil/liste yoksa (404, 409) null. Başlık ve kapak servis bağlı değilse boş gelir.
  Future<DailySong?> dailySong() async {
    final Map<String, dynamic> body;
    try {
      body = await _send('GET', '/recommend/daily');
    } on ApiException catch (e) {
      // Yalnızca gerçekten profil yoksa null; diğer 404/409 nedenleri (liste tükendi, grafik
      // kurulmadı) çağırana iletilir ki "profilini kur" yanlış yönlendirmesi çıkmasın.
      if (e.status == 404 && e.message.contains('profil')) return null;
      rethrow;
    }
    return DailySong(
      listId: body['list_id'] as int,
      track: body['track'] as int?,
      entry: ListEntry(
        body['position'] as int,
        (body['name'] as String?) ?? '?',
        body['title'] as String?,
        (body['reasons'] as List)
            .map((r) => Reason(r['seed_id'] as int, (r['seed_name'] as String?) ?? '?',
                (r['share'] as num).toDouble(), r['is_anchor'] as bool))
            .toList(),
        artistId: body['artist_id'] as int?,
        artistImage: body['artist_image'] as String?,
      ),
      artists: (body['artists'] as List?)?.cast<String>() ?? const <String>[],
      image: body['image'] as String?,
    );
  }

  Future<Map<String, dynamic>> _send(String method, String path,
      [Object? json, Duration timeout = requestTimeout, bool retry = true]) async {
    final req = http.Request(method, Uri.parse('$apiBase$path'));
    if (json != null) {
      req.headers['Content-Type'] = 'application/json';
      req.body = jsonEncode(json);
    }
    final res = await _exec(req, timeout, retry: retry);
    await _throwIfError(res);
    final text = utf8.decode(res.bodyBytes);
    if (text.isEmpty) return {};
    final decoded = jsonDecode(text);
    return decoded is List ? {'_list': decoded} : decoded as Map<String, dynamic>;
  }

  /// Profil fotoğrafını sunucuya yazar (`PUT /me/photo`, ham JPEG); döner: yeni ETag.
  Future<String> putPhoto(Uint8List jpeg) async {
    final req = http.Request('PUT', Uri.parse('$apiBase/me/photo'))
      ..headers['Content-Type'] = 'image/jpeg'
      ..bodyBytes = jpeg;
    final res = await _exec(req, photoTimeout);
    await _throwIfError(res);
    return (jsonDecode(utf8.decode(res.bodyBytes)) as Map)['etag'] as String;
  }

  /// `GET /me/photo`; [etag] verilirse değişmediyse [PhotoFetch.notModified], sunucuda
  /// fotoğraf yoksa [PhotoFetch.gone] döner.
  Future<PhotoFetch> getPhoto({String? etag}) async {
    final req = http.Request('GET', Uri.parse('$apiBase/me/photo'));
    if (etag != null) req.headers['If-None-Match'] = '"$etag"';
    final res = await _exec(req, photoTimeout);
    if (res.statusCode == 304) return const PhotoFetch.notModified();
    if (res.statusCode == 404) return const PhotoFetch.gone();
    await _throwIfError(res);
    final raw = res.headers['etag'] ?? '';
    return PhotoFetch.ok(res.bodyBytes, raw.replaceAll('"', ''));
  }

  Future<void> deletePhoto() async {
    final res = await _exec(http.Request('DELETE', Uri.parse('$apiBase/me/photo')), photoTimeout);
    await _throwIfError(res);
  }

  /// Ortak aktarım: oturum başlığı, zaman aşımı, çevrimdışı ve "sunucu uyanıyor" ipucu.
  /// GET istekleri zaman aşımında ya da 429/502/503/504'te bir kez yeniden denenir (`retry`);
  /// POST/PUT/DELETE asla (oy ve kayıt çift gitmesin).
  Future<http.Response> _exec(http.Request req, Duration timeout, {bool retry = true}) async {
    final problem = apiBaseProblem(apiBase, release: kReleaseMode);
    if (problem != null) throw ApiException(0, problem);
    final canRetry = retry && req.method == 'GET';
    try {
      final res = await _execOnce(_copy(req), timeout);
      if (canRetry && _retryStatuses.contains(res.statusCode)) {
        final after = _retryAfter(res);
        if (after != null && after > _maxRetryAfter) return res;
        await Future<void>.delayed(after ?? getRetryDelay);
        return await _execOnce(_copy(req), timeout);
      }
      return res;
    } on ApiException catch (e) {
      if (canRetry && e.kind == ApiFailure.timeout) {
        return await _execOnce(_copy(req), timeout);
      }
      rethrow;
    }
  }

  /// `http.Request` bir kez gönderilince kullanılamaz; yeniden deneme için kopya çıkarılır.
  http.Request _copy(http.Request r) {
    final c = http.Request(r.method, r.url)..headers.addAll(r.headers);
    if (r.bodyBytes.isNotEmpty) c.bodyBytes = r.bodyBytes;
    return c;
  }

  Future<http.Response> _execOnce(http.Request req, Duration timeout) async {
    if (_session != null) req.headers['Authorization'] = 'Bearer $_session';
    // Soğuk başlangıçta (sunucu uyku) uzun süren istek: kullanıcıya "uyanıyor" ipucu göster.
    var slow = false;
    final slowTimer = Timer(slowRequestHint, () {
      slow = true;
      slowRequests.value++;
    });
    try {
      return await (() async => http.Response.fromStream(await _http.send(req)))()
          .timeout(timeout);
    } on TimeoutException {
      throw ApiException(0, 'Sunucu yanıt vermedi (uyanıyor olabilir), biraz sonra tekrar dene',
          kind: ApiFailure.timeout);
    } on SocketException {
      throw ApiException(0, 'İnternet bağlantısı yok', kind: ApiFailure.offline);
    } on http.ClientException {
      throw ApiException(0, 'İnternet bağlantısı yok', kind: ApiFailure.offline);
    } finally {
      slowTimer.cancel();
      if (slow) slowRequests.value--;
    }
  }

  Future<void> _throwIfError(http.Response res) async {
    if (res.statusCode < 400) return;
    var message = friendlyStatus(res.statusCode);
    try {
      final d = (jsonDecode(utf8.decode(res.bodyBytes)) as Map)['detail'];
      if (d is String) message = d;
    } catch (_) {}
    if (res.statusCode == 401) {
      _session = null;
      try {
        await _storage.delete(key: _key);
      } catch (_) {}
      onUnauthorized?.call();
    }
    throw ApiException(res.statusCode, message, retryAfter: _retryAfter(res));
  }
}

class _SecureOutboxStore implements OutboxStore {
  _SecureOutboxStore(this._s);
  final FlutterSecureStorage _s;
  @override
  Future<String?> read(String key) => _s.read(key: key);
  @override
  Future<void> write(String key, String value) => _s.write(key: key, value: value);
  @override
  Future<void> delete(String key) => _s.delete(key: key);
}

class _ApiOutboxBackend implements OutboxBackend {
  _ApiOutboxBackend(this._api);
  final Api _api;
  @override
  Future<int?> castVote(int track, int vote, {String? source, String? clientEventId}) =>
      _api.castVote(track, vote, source: source, clientEventId: clientEventId);
  @override
  Future<void> markUnheard(int track, {String? source, String? clientEventId}) =>
      _api.markUnheard(track, source: source, clientEventId: clientEventId);
  @override
  Future<void> addLater(int track) => _api.addLater(track);
  @override
  Future<int?> currentVote(int track) => _api.currentVote(track);
}

/// `GET /me/photo` sonucu: 200 (bayt + ETag), 304 (değişmedi) ya da 404 (sunucuda yok).
class PhotoFetch {
  const PhotoFetch.ok(Uint8List this.bytes, String this.etag) : state = PhotoState.ok;
  const PhotoFetch.notModified()
      : state = PhotoState.notModified,
        bytes = null,
        etag = null;
  const PhotoFetch.gone()
      : state = PhotoState.gone,
        bytes = null,
        etag = null;
  final PhotoState state;
  final Uint8List? bytes;
  final String? etag;
}

enum PhotoState { ok, notModified, gone }
