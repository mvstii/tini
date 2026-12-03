import 'package:flutter/material.dart';

import 'cosmic_colors.dart';
import 'tini_tokens.dart';
import 'transitions.dart';

/// Tip ölçeği [TiniTokens] yazı stillerinden gelir (Inter / Inter Display).
/// Metin üç kademe: birincil, [TiniCosmicColors.textSecondary], [TiniCosmicColors.textTertiary].
TextTheme tiniTextTheme(TextTheme base, TiniCosmicColors c) {
  TextStyle? t(TextStyle? s, TextStyle token, {Color? color}) =>
      s?.merge(token).copyWith(color: color);
  return base.copyWith(
    headlineSmall: t(base.headlineSmall, TiniTokens.screenTitle),
    titleLarge: t(base.titleLarge, TiniTokens.section),
    titleMedium: t(base.titleMedium, TiniTokens.cardTitle),
    titleSmall: t(base.titleSmall, TiniTokens.bodyStrong),
    bodyLarge: t(base.bodyLarge, TiniTokens.bodyLarge),
    bodyMedium: t(base.bodyMedium, TiniTokens.body, color: c.textSecondary),
    bodySmall: t(base.bodySmall, TiniTokens.secondary, color: c.textTertiary),
    labelMedium: t(base.labelMedium, TiniTokens.secondary.copyWith(fontWeight: FontWeight.w600), color: c.textSecondary),
    labelSmall: t(base.labelSmall, TiniTokens.caption, color: c.textTertiary),
  ).apply(fontFamily: 'Inter');
}

/// Uygulama teması (açılış ve ana uygulama ortak): renk şeması ve yüzeyler tokenlardan gelir.
ThemeData tiniTheme(Brightness b) {
  final dark = b == Brightness.dark;
  final c = dark ? TiniCosmicColors.dark : TiniCosmicColors.light;
  final t = dark ? TiniTokens.dark : TiniTokens.light;
  return ThemeData(
    colorScheme: ColorScheme.fromSeed(seedColor: TiniTokens.activeTab, brightness: b).copyWith(
      primary: c.primary,
      onPrimary: dark ? TiniTokens.onBrand : Colors.white,
      surface: c.scaffold,
      onSurface: t.text,
      onSurfaceVariant: c.textSecondary,
      surfaceContainerLowest: c.scaffold,
      surfaceContainerLow: c.card,
      surfaceContainer: c.card,
      surfaceContainerHigh: c.raised,
      surfaceContainerHighest: c.highlight,
    ),
    useMaterial3: true,
    fontFamily: 'Inter',
    scaffoldBackgroundColor: c.scaffold,
    pageTransitionsTheme: tiniPageTransitions,
    textTheme: tiniTextTheme(ThemeData(brightness: b).textTheme, c),
    cardTheme: CardThemeData(
      color: c.card,
      elevation: 0,
      margin: EdgeInsets.zero,
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(TiniTokens.rMd)),
    ),
    dividerTheme: DividerThemeData(color: c.highlight.withValues(alpha: 0.5), space: 1),
    extensions: [c, t],
  );
}
