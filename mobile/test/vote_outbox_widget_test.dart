import 'dart:convert';
import 'dart:io' show SocketException;

import 'package:flutter/material.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:tini/api.dart';
import 'package:tini/screens/rating_screen.dart';
import 'package:tini/strings.dart';
import 'package:tini/vote_outbox.dart';

class _Mem extends FlutterSecureStorage {
  final Map<String, String> m = {'session': 'T'};
  @override
  Future<String?> read({required String key, iOptions, aOptions, lOptions, webOptions, mOptions, wOptions}) async => m[key];
  @override
  Future<void> write({required String key, required String? value, iOptions, aOptions, lOptions, webOptions, mOptions, wOptions}) async {
    if (value != null) m[key] = value;
  }

  @override
  Future<void> delete({required String key, iOptions, aOptions, lOptions, webOptions, mOptions, wOptions}) async => m.remove(key);
}

class _Fake {
  _Fake({this.total = 0});
  final int total;
  final bool offline = true;
  final List<String> calls = [];
  final mem = _Mem();

  late final Api api = Api(
    client: MockClient((req) async {
      calls.add('${req.method} ${req.url.path}');
      if (req.url.path.startsWith('/votes') && req.method == 'POST') {
        if (offline) throw const SocketException('yok');
        return http.Response('{}', 201);
      }
      switch (req.url.path) {
        case '/votes/history':
          return http.Response(jsonEncode({'total': total, 'items': []}), 200);
        case '/votes/queue':
          return http.Response.bytes(
            utf8.encode(jsonEncode({
              'remaining': 2,
              'stale': 0,
              'items': [
                {'track': 1, 'title': 'Alpha', 'artists': ['A']},
                {'track': 2, 'title': 'Beta', 'artists': ['B']},
              ],
            })),
            200,
          );
        case '/profile/rebuild':
          return http.Response('{"version": 1}', 201);
      }
      return http.Response('{}', 200);
    }),
    storage: mem,
  );
}

Future<void> _open(WidgetTester tester, Api api) async {
  await api.restore();
  await tester.pumpWidget(MaterialApp(home: Scaffold(body: RatingScreen(api: api))));
  await tester.pumpAndSettle();
}

void main() {
  testWidgets('offline vote: card does not come back, the vote waits in the outbox', (tester) async {
    final f = _Fake();
    await _open(tester, f.api);
    expect(find.text('Alpha'), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('vote-4')));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 500));

    expect(find.text('Beta'), findsOneWidget);
    expect(find.text('Alpha'), findsNothing); // geri gelmedi
    expect(f.api.outbox.pending, 1);
    expect(f.mem.m[VoteOutbox.storeKey], contains('"track":1')); // diske yazıldı
    expect(find.text(TiniStrings.voteDropped), findsNothing);

    f.api.outbox.cancelRetry();
    await tester.pumpAndSettle();
  });

  testWidgets('permanent rejection (404) puts the card back and tells the user', (tester) async {
    final api = Api(
      client: MockClient((req) async {
        if (req.method == 'POST' && req.url.path == '/votes') {
          return http.Response('{"detail":"yok"}', 404);
        }
        if (req.url.path == '/votes/queue') {
          return http.Response.bytes(
            utf8.encode(jsonEncode({
              'remaining': 2,
              'stale': 0,
              'items': [
                {'track': 1, 'title': 'Alpha', 'artists': ['A']},
                {'track': 2, 'title': 'Beta', 'artists': ['B']},
              ],
            })),
            200,
          );
        }
        if (req.url.path == '/votes/history') {
          return http.Response(jsonEncode({'total': 0, 'items': []}), 200);
        }
        return http.Response('{}', 200);
      }),
      storage: _Mem(),
    );
    await _open(tester, api);
    await tester.tap(find.byKey(const ValueKey('vote-4')));
    await tester.pumpAndSettle();
    expect(api.outbox.pending, 0);
    expect(find.text('Alpha'), findsOneWidget);
    expect(find.text(TiniStrings.voteDropped), findsOneWidget);
  });

  testWidgets('building the profile offline does not hang and warns about pending votes', (tester) async {
    final f = _Fake(total: tourVotes);
    await _open(tester, f.api);
    await tester.tap(find.byKey(const ValueKey('vote-4')));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 100));
    expect(f.api.outbox.pending, 1);

    await tester.tap(find.text('Profili Kur'));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 100));
    expect(f.calls, contains('POST /profile/rebuild')); // beklemeden kuruldu
    expect(find.text(TiniStrings.profileWithPending(1)), findsOneWidget);
    f.api.outbox.cancelRetry();
    await tester.pumpAndSettle();
  });

  testWidgets('a pending track is dropped from incoming cards', (tester) async {
    final f = _Fake();
    f.mem.m[VoteOutbox.storeKey] = jsonEncode([
      {'id': 'x', 'kind': 'vote', 'track': 1, 'vote': 5, 'ts': 1, 'ambiguous': false},
    ]);
    await _open(tester, f.api);
    expect(find.text('Alpha'), findsNothing); // oyu bekleyen parça yeniden sorulmaz
    expect(find.text('Beta'), findsOneWidget);
    f.api.outbox.cancelRetry();
    await tester.pumpAndSettle();
  });
}
