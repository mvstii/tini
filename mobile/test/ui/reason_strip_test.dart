import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:tini/api.dart';
import 'package:tini/screens/list_screen.dart';
import 'package:tini/strings.dart';
import 'package:tini/theme/cosmic_colors.dart';
import 'package:tini/theme/tini_tokens.dart';
import 'package:tini/ui/components/components.dart';
import 'package:tini/widgets/info_sheet.dart';

double _contrast(Color a, Color b) {
  final la = a.computeLuminance(), lb = b.computeLuminance();
  return (math.max(la, lb) + 0.05) / (math.min(la, lb) + 0.05);
}

Widget _host(Widget child, {bool light = false, double scale = 1}) => MaterialApp(
      theme: ThemeData(
        brightness: light ? Brightness.light : Brightness.dark,
        extensions: light
            ? [TiniCosmicColors.light, TiniTokens.light]
            : [TiniCosmicColors.dark, TiniTokens.dark],
      ),
      builder: (c, w) => MediaQuery(
        data: MediaQuery.of(c).copyWith(textScaler: TextScaler.linear(scale)),
        child: w!,
      ),
      home: Scaffold(body: Center(child: child)),
    );

void main() {
  group('reasonStripShares', () {
    test('empty / NaN / non-positive -> empty', () {
      expect(reasonStripShares(const []), isEmpty);
      expect(reasonStripShares([double.nan, 0, -1, double.infinity]), isEmpty);
    });
    test('sorts desc, keeps top 3', () {
      expect(reasonStripShares([0.1, 0.4, 0.2, 0.05]), [0.4, 0.2, 0.1]);
    });
    test('sum > 1 is normalized', () {
      final r = reasonStripShares([0.8, 0.6]);
      expect(r.fold<double>(0, (a, b) => a + b), closeTo(1, 1e-9));
      expect(r[0] / r[1], closeTo(0.8 / 0.6, 1e-9));
    });
    test('NaN dropped but valid ones kept', () {
      expect(reasonStripShares([double.nan, 0.3]), [0.3]);
    });
  });

  group('ReasonStrip', () {
    testWidgets('empty shares shrink', (t) async {
      await t.pumpWidget(_host(const SizedBox(width: 200, child: ReasonStrip(shares: []))));
      expect(find.byKey(const ValueKey('reason-strip')), findsNothing);
    });
    testWidgets('1 segment is share of width', (t) async {
      await t.pumpWidget(_host(const SizedBox(width: 200, child: ReasonStrip(shares: [0.3]))));
      expect(t.getSize(find.byKey(const ValueKey('reason-strip-seg-0'))).width, closeTo(60, 0.01));
      expect(find.byKey(const ValueKey('reason-strip-seg-1')), findsNothing);
      expect(t.getSize(find.byKey(const ValueKey('reason-strip'))).height, TiniTokens.reasonStripHeight);
    });
    testWidgets('3 segments', (t) async {
      await t.pumpWidget(
        _host(const SizedBox(width: 200, child: ReasonStrip(shares: [0.5, 0.3, 0.1]))),
      );
      for (var i = 0; i < 3; i++) {
        expect(find.byKey(ValueKey('reason-strip-seg-$i')), findsOneWidget);
      }
    });
    testWidgets('unbounded width shrinks', (t) async {
      await t.pumpWidget(
        _host(const Row(children: [ReasonStrip(shares: [0.5])])),
      );
      expect(find.byKey(const ValueKey('reason-strip')), findsNothing);
    });
  });

  group('ReasonSentence', () {
    final e = ListEntry(1, 'X', null, [
      Reason(1, 'Seed', 0.6, true),
      Reason(2, 'Other', 0.3, false),
    ]);
    testWidgets('badge, bold anchor name, spoken label', (t) async {
      final h = t.ensureSemantics();
      await t.pumpWidget(_host(ReasonSentence(e)));
      expect(find.byType(VoteBadge), findsOneWidget);
      final rich = t.widget<RichText>(find.byType(RichText).first);
      final spans = <TextSpan>[];
      rich.text.visitChildren((s) {
        if (s is TextSpan) spans.add(s);
        return true;
      });
      final name = spans.firstWhere((s) => s.text == 'Seed');
      expect(name.style?.fontWeight, FontWeight.w700);
      final label = t.getSemantics(find.byType(ReasonSentence)).label;
      expect(label, contains(TiniStrings.gaveVote(6)));
      expect(label, isNot(contains('★')));
      h.dispose();
    });
    testWidgets('no anchors -> noAnchorReason', (t) async {
      await t.pumpWidget(_host(ReasonSentence(ListEntry(1, 'X', null, []))));
      expect(find.text(TiniStrings.noAnchorReason), findsOneWidget);
      expect(find.byType(VoteBadge), findsNothing);
    });
    test('reasonText unchanged', () {
      expect(reasonText(e), 'Sevdiğin sanatçılara benzediği için: ★ Seed %60, Other %30');
    });
  });

  group('voteBorderColor / danger contrast', () {
    test('light borders >= 3:1 against surface', () {
      for (var v = 1; v <= 6; v++) {
        expect(
          _contrast(voteBorderColor(v, Brightness.light), TiniTokens.light.surface1),
          greaterThanOrEqualTo(3),
          reason: 'vote $v',
        );
      }
    });
    test('dark keeps vote colors', () {
      for (var v = 1; v <= 6; v++) {
        expect(voteBorderColor(v, Brightness.dark), TiniVote.color(v));
      }
    });
    test('light objection color >= 4.5:1 on sheet', () {
      final err = ThemeData(brightness: Brightness.light).colorScheme.error;
      expect(_contrast(err, TiniTokens.light.sheet), greaterThanOrEqualTo(4.5));
    });
  });

  group('tap targets and selected hint', () {
    testWidgets('VoteRow meets guideline', (t) async {
      final h = t.ensureSemantics();
      await t.pumpWidget(_host(VoteRow(selected: 3, onVote: (_) {})));
      await expectLater(t, meetsGuideline(androidTapTargetGuideline));
      h.dispose();
    });
    testWidgets('InfoIconButton meets guideline', (t) async {
      final h = t.ensureSemantics();
      await t.pumpWidget(_host(const InfoIconButton(title: 'a', body: 'b')));
      await expectLater(t, meetsGuideline(androidTapTargetGuideline));
      h.dispose();
    });
    testWidgets('selected shows check icon, others do not; 2.0x no overflow', (t) async {
      await t.pumpWidget(_host(VoteRow(selected: 2, onVote: (_) {}), scale: 2));
      expect(find.byKey(const ValueKey('vote-selected-check')), findsOneWidget);
      expect(t.takeException(), isNull);
      expect(t.getSize(find.byKey(const ValueKey('vote-1'))).width, greaterThanOrEqualTo(kMinInteractiveDimension));
    });
  });
}
