import 'dart:async';
import 'dart:convert';

import 'package:crypto/crypto.dart';
import 'package:flutter/foundation.dart';

import 'api.dart' show ApiException, ApiFailure;

/// Giden kutusundaki işin türü. `revert`: geri alma ile yazılan önceki oy.
enum OutboxKind { vote, unheard, later, revert }

/// Bir işin bellek içi sonucu: sunucuya ulaştı ya da kalıcı hatayla atıldı.
enum OutboxOutcome { sent, dropped }

typedef OutboxDone = void Function(OutboxOutcome outcome, {int? predicted});

/// Giden kutusunun anahtar-değer deposu (üretimde `FlutterSecureStorage`, testte bellek).
abstract class OutboxStore {
  Future<String?> read(String key);
  Future<void> write(String key, String value);
  Future<void> delete(String key);
}

/// Gönderim uçları (üretimde `Api`, testte sahte).
abstract class OutboxBackend {
  Future<int?> castVote(int track, int vote, {String? source, String? clientEventId});
  Future<void> markUnheard(int track, {String? source, String? clientEventId});
  Future<void> addLater(int track);

  /// Kullanıcının parçadaki güncel oyu (yoksa null); belirsiz yeniden gönderimde mutabakat.
  Future<int?> currentVote(int track);
}

class OutboxOp {
  OutboxOp({
    required this.id,
    required this.kind,
    required this.track,
    this.vote,
    this.source,
    required this.ts,
    this.ambiguous = false,
  });

  final String id;
  final OutboxKind kind;
  final int track;
  final int? vote;
  final String? source;
  final int ts; // epoch ms
  bool ambiguous; // zaman aşımı: sunucu işlemiş olabilir
  int opaqueFailures = 0; // bellek içi: ApiException dışı hata sayısı (sonsuz döngü freni)

  Map<String, Object?> toJson() => {
        'id': id,
        'kind': kind.name,
        'track': track,
        'vote': ?vote,
        'source': ?source,
        'ts': ts,
        'ambiguous': ambiguous,
      };

  static OutboxOp? fromJson(Object? j) {
    if (j is! Map) return null;
    final kind = OutboxKind.values.where((k) => k.name == j['kind']);
    final id = j['id'];
    final track = j['track'];
    if (kind.isEmpty || id is! String || track is! int) return null;
    final vote = j['vote'];
    final needsVote = kind.first == OutboxKind.vote || kind.first == OutboxKind.revert;
    if (needsVote && vote is! int) return null;
    final source = j['source'];
    final ts = j['ts'];
    return OutboxOp(
      id: id,
      kind: kind.first,
      track: track,
      vote: vote is int ? vote : null,
      source: source is String ? source : null,
      ts: ts is int ? ts : 0,
      ambiguous: j['ambiguous'] == true,
    );
  }
}

enum _Result { sent, transient, ambiguous, unauthorized, permanent }

/// Oy/Unheard/Sonra-dinle yazımlarının cihazda kalıcı, sıralı (FIFO) giden kutusu.
///
/// Yazım gönderilmeden ÖNCE buraya girer; yalnız sunucu 2xx verince silinir. Geçici hata
/// (ağ, zaman aşımı, 5xx, 429) baştaki işi tutar ve gönderimi durdurur (sıra korunur);
/// 401'de iş silinmez; diğer 4xx kalıcı sayılır ve iş atılır. Bellekteki liste kaynaktır,
/// her değişimde tamamı yazılır. Hesap değişirse ya da çıkışta kutu boşaltılır.
class VoteOutbox extends ChangeNotifier {
  VoteOutbox({
    required OutboxStore store,
    required OutboxBackend backend,
    DateTime Function()? now,
    this.maxOps = 1000,
    this.baseBackoff = const Duration(seconds: 2),
    this.maxBackoff = const Duration(seconds: 60),
  })  : _store = store, // ignore: prefer_initializing_formals
        _backend = backend, // ignore: prefer_initializing_formals
        _now = now ?? DateTime.now;

  static const storeKey = 'vote_outbox';
  static const ownerKey = 'vote_outbox_owner';

  /// Sahip kaydı: küçük harfli e-postanın SHA-256 hex özeti (düz e-posta saklanmaz).
  @visibleForTesting
  static String ownerDigest(String email) =>
      sha256.convert(utf8.encode(email.toLowerCase())).toString();

  final OutboxStore _store;
  final OutboxBackend _backend;
  final DateTime Function() _now;
  final int maxOps;
  final Duration baseBackoff;
  final Duration maxBackoff;

  final List<OutboxOp> _ops = [];
  final Map<String, OutboxDone> _done = {};
  Future<void>? _loading;
  bool _loaded = false; // disk başarıyla okundu (yazma yalnız bundan sonra)
  Future<void> _chain = Future.value(); // depo yazımları/okumaları tek sırada
  Future<void>? _drain;
  int _drainGen = -1;
  int _gen = 0; // clear/sahip değişimi: uçuştaki yanıt temizlenmiş kutuya yazılmasın
  int _failed = 0;
  int _attempt = 0;
  int _counter = 0;
  Timer? _retry;
  bool _disposed = false;

  /// Gönderilmemiş iş sayısı.
  int get pending => _ops.length;
  bool get busy => _ops.isNotEmpty;
  bool get isFull => _ops.length >= maxOps;

  /// Kalıcı hatayla atılan iş sayısı (bu oturumda).
  int get failedCount => _failed;
  /// Diskteki işler yüklenince tamamlanır (kuyruk, bekleyen parçaları bilerek başlasın).
  Future<void> get ready => _ensureLoaded();

  bool hasPending(int track) => _ops.any((o) => o.track == track);

  /// İşi kutuya ekler (bellekte anında; diske sıralı yazılır) ve gönderimi tetikler.
  /// Kutu doluysa false döner ve iş eklenmez (eski iş atılmaz).
  bool add(
    OutboxKind kind,
    int track, {
    int? vote,
    String? source,
    OutboxDone? onDone,
  }) {
    if (isFull) return false;
    final op = OutboxOp(
      id: '${_now().microsecondsSinceEpoch}-${_counter++}',
      kind: kind,
      track: track,
      vote: vote,
      source: source,
      ts: _now().millisecondsSinceEpoch,
    );
    _ops.add(op);
    if (onDone != null) _done[op.id] = onDone;
    _persist();
    _notify();
    if (_retry == null) unawaited(resume()); // geri çekilme beklerken her oyda denenmez
    return true;
  }

  /// Boşaltmayı (yeniden) başlatır; boşalınca ya da geçici/401 hatada durunca tamamlanır.
  Future<void> resume() {
    _retry?.cancel();
    _retry = null;
    final running = _drain;
    if (running != null && _drainGen == _gen) return running;
    final gen = _gen;
    _drainGen = gen;
    late final Future<void> f;
    f = _run(gen).whenComplete(() {
      if (identical(_drain, f)) _drain = null;
    });
    _drain = f;
    return f;
  }

  /// Profil kurma gibi akışlar için: boşalınca ya da hata gönderimi durdurunca döner (takılmaz).
  Future<void> drainOrHalt() => resume();

  /// Girişte: kutu bu e-postaya ait değilse atılır (başka hesaba oy yazılmaz).
  Future<void> setOwner(String email) => _enqueue(() async {
        await _ensureLoaded();
        String? cur;
        try {
          cur = await _store.read(ownerKey);
        } catch (_) {}
        final digest = ownerDigest(email);
        if (cur == digest) return;
        if (cur != null && cur == email.toLowerCase()) {
          // Eski sürümden düz metin sahip: kutuyu atmadan özete yükselt.
          try {
            await _store.write(ownerKey, digest);
          } catch (_) {}
          return;
        }
        if (cur != null || _ops.isNotEmpty) _dropAll();
        try {
          await _store.write(ownerKey, digest);
        } catch (_) {}
        await _writeOps();
      });

  /// Çıkış / hesap silme: kutu ve sahip kaydı kalıcı olarak silinir.
  Future<void> clear() {
    _dropAll();
    return _enqueue(() async {
      for (final k in [storeKey, ownerKey]) {
        try {
          await _store.delete(k);
        } catch (_) {}
      }
    });
  }

  /// Geri çekilme zamanlayıcısını durdurur (test/kapanış).
  void cancelRetry() {
    _retry?.cancel();
    _retry = null;
  }

  void _dropAll() {
    _gen++;
    _ops.clear();
    _done.clear();
    _failed = 0;
    _attempt = 0;
    _loaded = true;
    _loading ??= Future.value(); // diskteki eski içerik geri yüklenmesin
    cancelRetry();
    _notify();
  }

  Future<void> _enqueue(Future<void> Function() f) {
    final next = _chain.then((_) async {
      try {
        await f();
      } catch (_) {}
    });
    _chain = next;
    return next;
  }

  void _persist() => unawaited(_enqueue(() async {
        await _ensureLoaded();
        if (!_loaded) {
          _loading = null; // okuma başarısızdı: diskin üstüne yazma, sonra tekrar dene
          await _ensureLoaded();
          if (!_loaded) return;
        }
        await _writeOps();
      }));

  Future<void> _writeOps() async {
    try {
      if (_ops.isEmpty) {
        await _store.delete(storeKey);
      } else {
        await _store.write(storeKey, jsonEncode([for (final o in _ops) o.toJson()]));
      }
    } catch (_) {
      // Yazılamazsa bellek içi gönderim sürer (eski davranış).
    }
  }

  Future<void> _ensureLoaded() => _loading ??= _load();

  Future<void> _load() async {
    final gen = _gen;
    List<OutboxOp> disk = const [];
    String? raw;
    var readOk = true;
    try {
      raw = await _store.read(storeKey);
    } catch (_) {
      readOk = false; // keystore hatası: anahtarı SİLME, yazma da yapma
    }
    if (readOk && raw != null) {
      try {
        final j = jsonDecode(raw);
        if (j is! List) throw const FormatException('liste değil');
        disk = [for (final e in j) ?OutboxOp.fromJson(e)];
      } catch (_) {
        // Yalnız gerçekten bozuk içerik silinir.
        try {
          await _store.delete(storeKey);
        } catch (_) {}
      }
    }
    if (gen != _gen) return; // yüklenirken temizlendi
    _loaded = readOk;
    _ops.insertAll(0, disk.take(maxOps));
    if (disk.isNotEmpty) _notify();
  }

  Future<void> _run(int gen) async {
    await _ensureLoaded();
    while (gen == _gen && _ops.isNotEmpty) {
      final op = _ops.first;
      final r = await _deliver(op);
      if (gen != _gen) return;
      switch (r.$1) {
        case _Result.unauthorized:
          return; // iş silinmez; aynı hesapla girişte resume() sürdürür
        case _Result.transient:
        case _Result.ambiguous:
          if (r.$1 == _Result.ambiguous && !op.ambiguous) {
            op.ambiguous = true;
            _persist();
          }
          _scheduleRetry();
          return;
        case _Result.sent:
        case _Result.permanent:
          _attempt = 0;
          _ops.removeAt(0);
          final sent = r.$1 == _Result.sent;
          if (!sent) _failed++;
          final cb = _done.remove(op.id);
          _persist();
          _notify();
          try {
            cb?.call(sent ? OutboxOutcome.sent : OutboxOutcome.dropped, predicted: r.$2);
          } catch (_) {}
      }
    }
  }

  void _scheduleRetry() {
    var d = baseBackoff * (1 << (_attempt > 10 ? 10 : _attempt));
    if (d > maxBackoff) d = maxBackoff;
    _attempt++;
    if (_disposed) return;
    _retry = Timer(d, () {
      _retry = null;
      unawaited(resume());
    });
  }

  Future<(_Result, int?)> _deliver(OutboxOp op) async {
    try {
      final isVote = op.kind == OutboxKind.vote || op.kind == OutboxKind.revert;
      if (op.ambiguous && isVote) {
        // Önceki deneme zaman aşımına uğradı: sunucu işlemiş olabilir (mutabakat).
        final cur = await _backend.currentVote(op.track);
        if (cur == op.vote) return (_Result.sent, null);
      }
      switch (op.kind) {
        case OutboxKind.vote:
        case OutboxKind.revert:
          final p = await _backend.castVote(op.track, op.vote!,
              source: op.source, clientEventId: op.id);
          return (_Result.sent, p);
        case OutboxKind.unheard:
          await _backend.markUnheard(op.track, source: op.source, clientEventId: op.id);
        case OutboxKind.later:
          await _backend.addLater(op.track);
      }
      return (_Result.sent, null);
    } on ApiException catch (e) {
      if (e.status == 401) return (_Result.unauthorized, null);
      if (e.kind == ApiFailure.timeout) return (_Result.ambiguous, null);
      if (e.status == 0 || e.status >= 500 || e.status == 429 || e.status == 408) {
        return (_Result.transient, null);
      }
      return (_Result.permanent, null); // 404 sahipsiz parça, 422 ...
    } catch (_) {
      // 2xx + bozuk gövde (FormatException) vb.: sunucu işlemiş olabilir -> en az belirsiz.
      // Sonsuz yeniden gönderim olmasın: 3. denemede teslim edilmiş sayılıp düşer.
      if (++op.opaqueFailures >= 3) return (_Result.sent, null);
      return (_Result.ambiguous, null);
    }
  }

  void _notify() {
    if (!_disposed) notifyListeners();
  }

  @override
  void dispose() {
    _disposed = true;
    _retry?.cancel();
    super.dispose();
  }
}
