import 'dart:async';
import 'dart:convert';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:tini/api.dart';
import 'package:tini/vote_outbox.dart';

class FakeStore implements OutboxStore {
  final Map<String, String> m = {};
  bool failWrite = false;
  bool failRead = false;
  int deletes = 0;
  @override
  Future<String?> read(String key) async {
    if (failRead) throw StateError('keystore');
    return m[key];
  }
  @override
  Future<void> write(String key, String value) async {
    if (failWrite) throw StateError('disk');
    m[key] = value;
  }

  @override
  Future<void> delete(String key) async {
    deletes++;
    m.remove(key);
  }
}

class FakeBackend implements OutboxBackend {
  final List<String> sent = [];
  final List<Object> errors = []; // sıradaki çağrılar için atılacak hatalar
  final Map<int, int?> current = {};
  int currentCalls = 0;
  final List<String?> eventIds = []; // her gönderimin client_event_id'si

  void _maybeThrow() {
    if (errors.isNotEmpty) throw errors.removeAt(0);
  }

  @override
  Future<int?> castVote(int track, int vote, {String? source, String? clientEventId}) async {
    eventIds.add(clientEventId);
    _maybeThrow();
    sent.add('v$track:$vote');
    return 3;
  }

  @override
  Future<void> markUnheard(int track, {String? source, String? clientEventId}) async {
    eventIds.add(clientEventId);
    _maybeThrow();
    sent.add('u$track');
  }

  @override
  Future<void> addLater(int track) async {
    _maybeThrow();
    sent.add('l$track');
  }

  @override
  Future<int?> currentVote(int track) async {
    currentCalls++;
    return current[track];
  }
}

ApiException offline() => ApiException(0, 'yok', kind: ApiFailure.offline);

VoteOutbox make(FakeStore s, FakeBackend b, {int maxOps = 1000}) => VoteOutbox(
      store: s,
      backend: b,
      maxOps: maxOps,
      baseBackoff: const Duration(milliseconds: 5),
      maxBackoff: const Duration(milliseconds: 20),
    );

Future<void> settle() => Future<void>.delayed(const Duration(milliseconds: 20));

void main() {
  test('sıra korunur ve gönderilince kutu boşalır, anahtar silinir', () async {
    final s = FakeStore(), b = FakeBackend();
    final o = make(s, b);
    o.add(OutboxKind.vote, 1, vote: 4);
    o.add(OutboxKind.unheard, 2);
    o.add(OutboxKind.later, 3);
    await o.resume();
    await settle();
    expect(b.sent, ['v1:4', 'u2', 'l3']);
    expect(o.pending, 0);
    expect(s.m.containsKey(VoteOutbox.storeKey), isFalse);
  });

  test('bekleyen oy diske yazılır; kapat-aç sonrası aynı sırayla gider', () async {
    final s = FakeStore(), b1 = FakeBackend()..errors.addAll([offline(), offline(), offline()]);
    final o1 = make(s, b1);
    o1.add(OutboxKind.vote, 1, vote: 4);
    o1.add(OutboxKind.vote, 1, vote: 6);
    o1.add(OutboxKind.later, 2);
    await o1.resume();
    o1.cancelRetry();
    await settle();
    expect(b1.sent, isEmpty);
    expect(s.m[VoteOutbox.storeKey], isNotNull);

    final b2 = FakeBackend();
    final o2 = make(s, b2); // yeni örnek = uygulama yeniden açıldı
    await o2.resume();
    await settle();
    expect(b2.sent, ['v1:4', 'v1:6', 'l2']); // son olay 6
    expect(o2.pending, 0);
  });

  test('geçici hata başı tutar ve gönderimi durdurur; sonra geri çekilmeyle gider', () async {
    final s = FakeStore();
    final b = FakeBackend()
      ..errors.addAll([
        ApiException(503, 'x'),
        ApiException(429, 'x'),
        ApiException(0, 'x', kind: ApiFailure.timeout),
      ]);
    final o = make(s, b);
    o.add(OutboxKind.vote, 1, vote: 5);
    o.add(OutboxKind.vote, 2, vote: 5);
    await o.resume();
    expect(o.pending, 2);
    expect(b.sent, isEmpty); // ikinci oy birinciyi geçmedi
    await Future<void>.delayed(const Duration(milliseconds: 300));
    expect(b.sent, ['v1:5', 'v2:5']);
    expect(o.pending, 0);
  });

  test('404/422 kalıcı: atılır, arkadakiler sürer, onDone dropped', () async {
    final s = FakeStore();
    final b = FakeBackend()..errors.addAll([ApiException(404, 'x'), ApiException(422, 'x')]);
    final o = make(s, b);
    final out = <OutboxOutcome>[];
    o.add(OutboxKind.vote, 1, vote: 5, onDone: (r, {predicted}) => out.add(r));
    o.add(OutboxKind.unheard, 2, onDone: (r, {predicted}) => out.add(r));
    o.add(OutboxKind.later, 3, onDone: (r, {predicted}) => out.add(r));
    await o.resume();
    await settle();
    expect(b.sent, ['l3']);
    expect(out, [OutboxOutcome.dropped, OutboxOutcome.dropped, OutboxOutcome.sent]);
    expect(o.failedCount, 2);
    expect(o.pending, 0);
  });

  test('401 silmez ve yeniden denemez; resume sürdürür', () async {
    final s = FakeStore();
    final b = FakeBackend()..errors.add(ApiException(401, 'x'));
    final o = make(s, b);
    for (var i = 1; i <= 5; i++) {
      o.add(OutboxKind.vote, i, vote: 4);
    }
    await o.resume();
    await Future<void>.delayed(const Duration(milliseconds: 60));
    expect(o.pending, 5);
    expect(s.m[VoteOutbox.storeKey], isNotNull);
    expect(b.sent, isEmpty);
    await o.resume(); // aynı hesapla giriş
    expect(b.sent.length, 5);
  });

  test('clear kutuyu ve sahibi siler; uçuştaki yanıt temizlenmiş kutuya yazılmaz', () async {
    final s = FakeStore();
    final gate = Completer<void>();
    final slow = _SlowBackend(gate.future);
    final o = VoteOutbox(store: s, backend: slow);
    await o.setOwner('a@x.com');
    o.add(OutboxKind.vote, 1, vote: 4);
    o.add(OutboxKind.vote, 2, vote: 4);
    await settle();
    expect(s.m[VoteOutbox.ownerKey], VoteOutbox.ownerDigest('a@x.com'));
    expect(slow.calls, 1); // ilk oy uçuşta
    await o.clear();
    gate.complete();
    await settle();
    expect(o.pending, 0);
    expect(s.m, isEmpty);
    expect(slow.calls, 1); // ikinci oy hiç gönderilmedi
  });

  test('farklı sahip kutuyu atar; aynı sahip korur', () async {
    final s = FakeStore(), b = FakeBackend()..errors.addAll([offline(), offline()]);
    final o1 = make(s, b);
    await o1.setOwner('a@x.com');
    o1.add(OutboxKind.vote, 1, vote: 4);
    await o1.resume();
    o1.cancelRetry();
    await settle();

    final same = make(s, FakeBackend()..errors.add(offline()));
    await same.setOwner('a@x.com');
    expect(same.pending, 1);
    same.cancelRetry();

    final other = make(s, FakeBackend());
    await other.setOwner('b@x.com');
    expect(other.pending, 0);
    expect(s.m.containsKey(VoteOutbox.storeKey), isFalse);
    expect(s.m[VoteOutbox.ownerKey], VoteOutbox.ownerDigest('b@x.com'));
  });

  test('sahip kaydı e-posta içermez; SHA-256 hex özetidir, büyük/küçük harf fark etmez', () async {
    final s = FakeStore();
    final o = make(s, FakeBackend());
    await o.setOwner('A@X.com');
    final v = s.m[VoteOutbox.ownerKey]!;
    expect(v.toLowerCase().contains('a@x.com'), isFalse);
    expect(v, matches(RegExp(r'^[0-9a-f]{64}$')));
    expect(v, VoteOutbox.ownerDigest('a@x.com'));
    expect(s.m.values.any((e) => e.contains('@')), isFalse);
  });

  test('eski düz metin sahip e-postayla eşleşirse özete yükseltilir, kutu korunur', () async {
    final s = FakeStore(), b = FakeBackend()..errors.addAll([offline(), offline()]);
    final o1 = make(s, b);
    await o1.setOwner('a@x.com');
    o1.add(OutboxKind.vote, 1, vote: 4);
    await o1.resume();
    o1.cancelRetry();
    await settle();
    s.m[VoteOutbox.ownerKey] = 'a@x.com'; // eski sürüm düz metin

    final o2 = make(s, FakeBackend()..errors.add(offline()));
    await o2.setOwner('A@x.com');
    expect(o2.pending, 1);
    o2.cancelRetry();
    expect(s.m[VoteOutbox.ownerKey], VoteOutbox.ownerDigest('a@x.com'));
    expect(s.m[VoteOutbox.storeKey], isNotNull);
  });

  test('eski düz metin sahip farklı e-postaysa kutu atılır', () async {
    final s = FakeStore(), b = FakeBackend()..errors.addAll([offline(), offline()]);
    final o1 = make(s, b);
    await o1.setOwner('a@x.com');
    o1.add(OutboxKind.vote, 1, vote: 4);
    await o1.resume();
    o1.cancelRetry();
    await settle();
    s.m[VoteOutbox.ownerKey] = 'a@x.com';

    final o2 = make(s, FakeBackend());
    await o2.setOwner('b@x.com');
    expect(o2.pending, 0);
    expect(s.m.containsKey(VoteOutbox.storeKey), isFalse);
    expect(s.m[VoteOutbox.ownerKey], VoteOutbox.ownerDigest('b@x.com'));
  });

  test('belirsiz (zaman aşımı) oy, sunucudaki güncel oy eşitse yeniden gönderilmez', () async {
    final s = FakeStore();
    final b = FakeBackend()..errors.add(ApiException(0, 't', kind: ApiFailure.timeout));
    final o = make(s, b);
    o.add(OutboxKind.vote, 7, vote: 6);
    await o.resume();
    await Future<void>.delayed(Duration.zero);
    expect(s.m[VoteOutbox.storeKey], contains('"ambiguous":true'));
    b.current[7] = 6; // sunucu aslında işlemişti
    await Future<void>.delayed(const Duration(milliseconds: 100));
    expect(b.currentCalls, greaterThan(0));
    expect(b.sent, isEmpty);
    expect(o.pending, 0);
  });

  test('keystore okuma hatası anahtarı silmez, diske yazmaz; düzelince oylar kaybolmaz', () async {
    final s = FakeStore();
    final saved = jsonEncode([
      {'id': 'x', 'kind': 'vote', 'track': 1, 'vote': 5, 'ts': 1, 'ambiguous': false},
    ]);
    s.m[VoteOutbox.storeKey] = saved;
    s.failRead = true;
    final b = FakeBackend()..errors.addAll(List.filled(100, offline()));
    final o = make(s, b);
    o.add(OutboxKind.vote, 2, vote: 4);
    await o.resume();
    o.cancelRetry();
    await settle();
    expect(s.deletes, 0);
    expect(s.m[VoteOutbox.storeKey], saved); // üzerine yazılmadı
    s.failRead = false;
    o.add(OutboxKind.vote, 3, vote: 4);
    await settle();
    final raw = s.m[VoteOutbox.storeKey]!;
    expect(raw, contains('"track":1'));
    expect(raw, contains('"track":3'));
    o.cancelRetry();
  });

  test('bozuk JSON silinir', () async {
    final s = FakeStore()..m[VoteOutbox.storeKey] = '{bozuk';
    final b = FakeBackend();
    final o = make(s, b);
    o.add(OutboxKind.vote, 1, vote: 5);
    await o.resume();
    await settle();
    expect(s.deletes, greaterThan(0));
    expect(b.sent, ['v1:5']);
  });

  test('2xx + JSON olmayan gövde (FormatException) belirsiz sayılır ve sonsuza dek tekrarlanmaz', () async {
    final s = FakeStore();
    final b = FakeBackend()..errors.addAll(List.filled(50, const FormatException('json değil')));
    final o = make(s, b);
    o.add(OutboxKind.vote, 7, vote: 6);
    await o.resume();
    await Future<void>.delayed(Duration.zero);
    expect(s.m[VoteOutbox.storeKey], contains('"ambiguous":true'));
    await Future<void>.delayed(const Duration(milliseconds: 300));
    expect(o.pending, 0); // fren: sonsuz döngü yok
    expect(50 - b.errors.length, lessThanOrEqualTo(3));
  });

  test('unheard ve later zaman aşımı: ambiguous işaretlenir, sonra yeniden gönderilir', () async {
    final s = FakeStore();
    final b = FakeBackend()..errors.addAll([ApiException(0, 't', kind: ApiFailure.timeout), ApiException(0, 't', kind: ApiFailure.timeout)]);
    final o = make(s, b);
    o.add(OutboxKind.unheard, 1);
    o.add(OutboxKind.later, 2);
    await o.resume();
    await Future<void>.delayed(Duration.zero);
    expect(s.m[VoteOutbox.storeKey], contains('"ambiguous":true'));
    expect(b.currentCalls, 0); // unheard için mutabakat yok
    await Future<void>.delayed(const Duration(milliseconds: 200));
    expect(b.sent, ['u1', 'l2']); // sıra korunur
    expect(o.pending, 0);
  });

  test('belirsiz oy, güncel oy farklıysa gönderilir', () async {
    final s = FakeStore();
    final b = FakeBackend()..errors.add(ApiException(0, 't', kind: ApiFailure.timeout));
    final o = make(s, b);
    o.add(OutboxKind.vote, 7, vote: 6);
    await o.resume();
    b.current[7] = 3;
    await Future<void>.delayed(const Duration(milliseconds: 100));
    expect(b.sent, ['v7:6']);
  });

  test('client_event_id: zaman aşımı sonrası yeniden gönderimde aynı kimlik, ops arasında farklı', () async {
    final s = FakeStore();
    final b = FakeBackend()..errors.add(ApiException(0, 't', kind: ApiFailure.timeout));
    final o = make(s, b);
    o.add(OutboxKind.unheard, 1);
    o.add(OutboxKind.unheard, 2);
    await o.resume();
    await Future<void>.delayed(const Duration(milliseconds: 200));
    expect(b.sent, ['u1', 'u2']);
    expect(b.eventIds.length, 3); // u1 (zaman aşımı) + u1 (tekrar) + u2
    expect(b.eventIds[0], isNotNull);
    expect(b.eventIds[0], b.eventIds[1]); // tekrar = aynı olay
    expect(b.eventIds[2], isNot(b.eventIds[0]));
    for (final id in b.eventIds) {
      expect(RegExp(r'^[A-Za-z0-9_-]{1,64}$').hasMatch(id!), isTrue);
    }
  });

  test('eşzamanlı 50 add kayıpsız ve sıralı gider', () async {
    final s = FakeStore(), b = FakeBackend()..errors.add(offline());
    final o = make(s, b);
    await Future.wait([
      for (var i = 0; i < 50; i++) Future(() => o.add(OutboxKind.vote, i, vote: 4)),
    ]);
    o.cancelRetry();
    await settle();
    final raw = s.m[VoteOutbox.storeKey]!;
    expect(RegExp('"track"').allMatches(raw).length, 50);
    await o.resume();
    await settle();
    expect(b.sent, [for (var i = 0; i < 50; i++) 'v$i:4']);
  });

  test('üst sınır: dolunca yeni iş reddedilir, eskisi atılmaz', () async {
    final s = FakeStore(), b = FakeBackend()..errors.add(offline());
    final o = make(s, b, maxOps: 3);
    expect(o.add(OutboxKind.vote, 1, vote: 4), isTrue);
    expect(o.add(OutboxKind.vote, 2, vote: 4), isTrue);
    expect(o.add(OutboxKind.vote, 3, vote: 4), isTrue);
    expect(o.add(OutboxKind.vote, 4, vote: 4), isFalse);
    expect(o.pending, 3);
    o.cancelRetry();
  });

  test('bozuk JSON boş sayılır ve anahtar silinir; yazılamayan depo çökertmez', () async {
    final s = FakeStore()..m[VoteOutbox.storeKey] = '{bozuk';
    final b = FakeBackend();
    final o = make(s, b);
    await o.resume();
    expect(o.pending, 0);
    expect(s.m.containsKey(VoteOutbox.storeKey), isFalse);

    s.failWrite = true;
    o.add(OutboxKind.vote, 1, vote: 5);
    await o.resume();
    await settle();
    expect(b.sent, ['v1:5']); // bellek içi gönderim sürdü
  });

  test('drainOrHalt çevrimdışıyken takılmaz', () async {
    final s = FakeStore(), b = FakeBackend()..errors.addAll(List.filled(20, offline()));
    final o = make(s, b);
    o.add(OutboxKind.vote, 1, vote: 5);
    await o.drainOrHalt().timeout(const Duration(seconds: 2));
    expect(o.pending, 1);
    o.cancelRetry();
  });

  test('Api: logout ve deleteAccount kutuyu siler; girişte sahip yazılır', () async {
    final mem = _Mem();
    final api = Api(
      client: MockClient((req) async {
        if (req.url.path == '/auth/login') return http.Response('{"token":"T"}', 200);
        if (req.url.path == '/votes') return http.Response('', 503);
        return http.Response('{}', 200);
      }),
      storage: mem,
    );
    await api.login(' A@X.com ', 'pw');
    expect(mem.m[VoteOutbox.ownerKey], VoteOutbox.ownerDigest('a@x.com'));
    api.outbox.add(OutboxKind.vote, 1, vote: 4);
    await Future<void>.delayed(const Duration(milliseconds: 30));
    api.outbox.cancelRetry();
    expect(mem.m[VoteOutbox.storeKey], isNotNull);
    await api.logout();
    expect(api.outbox.pending, 0);
    expect(mem.m.containsKey(VoteOutbox.storeKey), isFalse);
    expect(mem.m.containsKey(VoteOutbox.ownerKey), isFalse);

    await api.login('a@x.com', 'pw');
    api.outbox.add(OutboxKind.vote, 2, vote: 4);
    await Future<void>.delayed(const Duration(milliseconds: 30));
    api.outbox.cancelRetry();
    await api.deleteAccount('pw');
    expect(mem.m.containsKey(VoteOutbox.storeKey), isFalse);
    expect(mem.m.containsKey(VoteOutbox.ownerKey), isFalse);
  });

  test('Api: 401 yanıtı kutuyu silmez', () async {
    final mem = _Mem()..m['session'] = 'T';
    final api = Api(
      client: MockClient((req) async => http.Response('{"detail":"x"}', 401)),
      storage: mem,
    );
    await api.restore();
    api.outbox.add(OutboxKind.vote, 1, vote: 4);
    await Future<void>.delayed(const Duration(milliseconds: 50));
    expect(api.outbox.pending, 1);
    expect(mem.m[VoteOutbox.storeKey], isNotNull);
  });
}

class _SlowBackend implements OutboxBackend {
  _SlowBackend(this.gate);
  final Future<void> gate;
  int calls = 0;
  @override
  Future<int?> castVote(int track, int vote, {String? source, String? clientEventId}) async {
    calls++;
    await gate;
    return null;
  }

  @override
  Future<void> markUnheard(int track, {String? source, String? clientEventId}) async {}
  @override
  Future<void> addLater(int track) async {}
  @override
  Future<int?> currentVote(int track) async => null;
}

class _Mem extends FlutterSecureStorage {
  final Map<String, String> m = {};
  @override
  Future<String?> read({required String key, iOptions, aOptions, lOptions, webOptions, mOptions, wOptions}) async => m[key];
  @override
  Future<void> write({required String key, required String? value, iOptions, aOptions, lOptions, webOptions, mOptions, wOptions}) async {
    if (value != null) m[key] = value;
  }

  @override
  Future<void> delete({required String key, iOptions, aOptions, lOptions, webOptions, mOptions, wOptions}) async => m.remove(key);
}
