import 'dart:convert';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:tini/api.dart';
import 'package:tini/strings.dart';

class _Mem extends FlutterSecureStorage {
  @override
  Future<String?> read({
    required String key,
    iOptions,
    aOptions,
    lOptions,
    webOptions,
    mOptions,
    wOptions,
  }) async => 'T';
}

Future<int?> _cast(String body) async {
  final api = Api(
    client: MockClient((req) async => http.Response(body, 201)),
    storage: _Mem(),
  );
  await api.restore();
  return api.castVote(1, 6);
}

void main() {
  group('castVote predicted', () {
    test('missing field -> null', () async => expect(await _cast('{}'), isNull));
    test('empty body -> null', () async => expect(await _cast(''), isNull));
    test('int -> value', () async => expect(await _cast(jsonEncode({'predicted': 5})), 5));
    test('null -> null', () async => expect(await _cast('{"predicted":null}'), isNull));
    test('invalid type -> null', () async {
      expect(await _cast('{"predicted":"5"}'), isNull);
      expect(await _cast('{"predicted":5.5}'), isNull);
    });
  });

  group('predictionResult', () {
    test('formats labels', () {
      expect(
        TiniStrings.predictionResult(5, 6),
        'Tahminim: 5 · Çok iyi, senin oyun: 6 · Efsane',
      );
    });
    test('out-of-range is safe', () {
      expect(TiniStrings.predictionResult(0, 9), 'Tahminim: 0 · 0, senin oyun: 9 · 9');
    });
  });
}
