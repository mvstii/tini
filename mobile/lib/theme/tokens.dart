import 'package:flutter/material.dart';

import 'cosmic_colors.dart';
import 'tini_tokens.dart';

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
