import 'package:flutter_test/flutter_test.dart';
import 'package:tini/app_state.dart' show tourVotes;
import 'package:tini/levels.dart';

void main() {
  test('first level is the tour, later levels cost more votes', () {
    expect(votesToAdvance(1), tourVotes);
    expect(votesToAdvance(2), tourVotes + levelStepVotes);
    expect(votesToAdvance(3), tourVotes + 2 * levelStepVotes);
  });

  test('level boundaries are cumulative: 0, 30, 70, 120, 180', () {
    for (final (total, level, inLevel) in [
      (0, 1, 0),
      (29, 1, 29),
      (30, 2, 0),
      (69, 2, 39),
      (70, 3, 0),
      (119, 3, 49),
      (120, 4, 0),
      (180, 5, 0),
    ]) {
      final p = levelProgressFor(total);
      expect((p.level, p.inLevel), (level, inLevel), reason: 'total=$total');
    }
  });

  test('fraction stays in [0,1) and span matches the level', () {
    for (var t = 0; t < 700; t++) {
      final p = levelProgressFor(t);
      expect(p.span, votesToAdvance(p.level));
      expect(p.fraction, inInclusiveRange(0.0, 0.999));
    }
  });

  test('negative totals behave like zero', () {
    expect(levelProgressFor(-5).level, 1);
  });
}
