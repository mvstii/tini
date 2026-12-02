import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

void main() {
  test('lib/ (theme/ hariç) gömülü yarıçap ve yazı boyu içermez', () {
    // 1 ve 2 px: ince çubuk/ayraç detayı, token gerektirmez.
    final radius = RegExp(r'\bRadius\.circular\(\s*(\d+(\.\d+)?)\s*\)');
    final font = RegExp(r'fontSize:\s*\d');
    final bad = <String>[];
    for (final f in Directory('lib').listSync(recursive: true).whereType<File>()) {
      final p = f.path.replaceAll('\\', '/');
      if (!p.endsWith('.dart') || p.contains('/theme/')) continue;
      final src = f.readAsStringSync();
      for (final m in radius.allMatches(src)) {
        if (m.group(1) != '1' && m.group(1) != '2') bad.add('$p: ${m.group(0)}');
      }
      for (final m in font.allMatches(src)) {
        bad.add('$p: ${m.group(0)}');
      }
    }
    expect(bad, isEmpty, reason: bad.join('\n'));
  });
}
