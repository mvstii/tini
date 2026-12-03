import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:tini/theme/cosmic_colors.dart';
import 'package:tini/theme/tini_tokens.dart';
import 'package:tini/theme/tokens.dart';
import 'package:tini/widgets/brand.dart';
import 'package:tini/widgets/studio.dart';

double _contrast(Color a, Color b) {
  final la = a.computeLuminance(), lb = b.computeLuminance();
  final hi = la > lb ? la : lb, lo = la > lb ? lb : la;
  return (hi + 0.05) / (lo + 0.05);
}

void main() {
  for (final (name, c, t) in [
    ('koyu', TiniCosmicColors.dark, TiniTokens.dark),
    ('açık', TiniCosmicColors.light, TiniTokens.light),
  ]) {
    group('$name tema kontrastı', () {
      test('text ve textSecondary >= 4.5', () {
        for (final bg in [c.scaffold, c.card, c.raised]) {
          expect(_contrast(t.text, bg), greaterThanOrEqualTo(4.5), reason: '$bg');
          expect(_contrast(c.textSecondary, bg), greaterThanOrEqualTo(4.5), reason: '$bg');
        }
      });
      test('textTertiary >= 4.0', () {
        for (final bg in [c.scaffold, c.card]) {
          expect(_contrast(c.textTertiary, bg), greaterThanOrEqualTo(4.0), reason: '$bg');
        }
      });
      test('primary >= 4.5, activeTab >= 3.0', () {
        expect(_contrast(c.primary, c.scaffold), greaterThanOrEqualTo(4.5));
        expect(_contrast(TiniTokens.activeTab, c.scaffold), greaterThanOrEqualTo(3.0));
      });
    });
  }

  test('onBrand iki gradyan ucunda >= 4.5', () {
    for (final end in TiniTokens.brandGradient.colors) {
      expect(_contrast(TiniTokens.onBrand, end), greaterThanOrEqualTo(4.5), reason: '$end');
    }
  });

  test('marka gradyanı efsaneden ayrı; efsane değişmez', () {
    expect(TiniTokens.brandGradient.colors, const [Color(0xFFFF6B6B), Color(0xFFFFB84D)]);
    for (final c in [TiniCosmicColors.dark, TiniCosmicColors.light]) {
      expect(c.votes[6]!.gradient, TiniVote.efsaneGradient);
    }
  });

  for (final b in Brightness.values) {
    test('ColorScheme temadan gelir (${b.name})', () {
      final theme = tiniTheme(b);
      final c = b == Brightness.dark ? TiniCosmicColors.dark : TiniCosmicColors.light;
      expect(theme.colorScheme.primary, c.primary);
      expect(theme.colorScheme.surface, c.scaffold);
      expect(theme.scaffoldBackgroundColor, c.scaffold);
      expect(_contrast(theme.colorScheme.onPrimary, c.primary), greaterThanOrEqualTo(4.5));
    });

    testWidgets('StudioButton yazısı gradyanın her yerinde okunur (${b.name})', (tester) async {
      await tester.pumpWidget(MaterialApp(
        theme: tiniTheme(b),
        home: Scaffold(body: Center(child: StudioButton(label: 'Dene', onPressed: () {}))),
      ));
      final ink = tester.widget<Ink>(
          find.descendant(of: find.byType(StudioButton), matching: find.byType(Ink)));
      final colors = ((ink.decoration as BoxDecoration).gradient! as LinearGradient).colors;
      final fg = tester.widget<Text>(find.text('Dene')).style!.color!;
      for (final bg in colors) {
        expect(_contrast(fg, bg), greaterThanOrEqualTo(4.5), reason: '$bg');
      }
    });
  }

  testWidgets('BrandMark harfi onBrand ile çizilir', (tester) async {
    await tester.pumpWidget(const MaterialApp(home: BrandMark()));
    expect(tester.widget<Text>(find.text('T')).style!.color, TiniTokens.onBrand);
  });
}
