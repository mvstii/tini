import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:tini/api.dart';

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

Future<Api> _api(Future<http.Response> Function(http.Request) h) async {
  final api = Api(client: MockClient(h), storage: _Mem());
  await api.restore();
  return api;
}

const _fast = Duration(milliseconds: 1);

void main() {
  test('polls status until done', () async {
    final statuses = ['running', 'running', 'done'];
    final posts = <String>[];
    final api = await _api((req) async {
      if (req.method == 'POST') {
        posts.add(req.url.toString());
        return http.Response('{"status":"running"}', 202);
      }
      final s = statuses.removeAt(0);
      return http.Response(
          s == 'done' ? '{"status":"done","imported":7,"skipped":1}' : '{"status":"$s"}', 200);
    });
    final r = await api.importLibrary(pollInterval: _fast);
    expect([r.imported, r.skipped], [7, 1]);
    expect(posts.single, contains('background=true'));
  });

  test('old server answering 200 with result is accepted', () async {
    final api = await _api((req) async => http.Response('{"imported":3,"skipped":0}', 200));
    expect((await api.importLibrary(pollInterval: _fast)).imported, 3);
  });

  test('error status throws ApiException with detail', () async {
    final api = await _api((req) async => req.method == 'POST'
        ? http.Response('{"status":"running"}', 202)
        : http.Response('{"status":"error","detail":"Spotify yok"}', 200));
    expect(
      api.importLibrary(pollInterval: _fast),
      throwsA(isA<ApiException>().having((e) => e.message, 'message', 'Spotify yok')),
    );
  });

  test('idle (server restarted) restarts the job', () async {
    var posts = 0;
    var gets = 0;
    final api = await _api((req) async {
      if (req.method == 'POST') {
        posts++;
        return http.Response('{"status":"running"}', 202);
      }
      gets++;
      return http.Response(
          gets == 1 ? '{"status":"idle"}' : '{"status":"done","imported":1,"skipped":0}', 200);
    });
    await api.importLibrary(pollInterval: _fast);
    expect(posts, 2);
  });

  test('gives up after maxWait', () async {
    final api = await _api((req) async => req.method == 'POST'
        ? http.Response('{"status":"running"}', 202)
        : http.Response('{"status":"running"}', 200));
    expect(
      api.importLibrary(pollInterval: _fast, maxWait: const Duration(milliseconds: 20)),
      throwsA(isA<ApiException>()),
    );
  });
}
