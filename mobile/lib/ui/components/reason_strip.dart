import 'package:flutter/material.dart';

import '../../theme/tini_tokens.dart';

/// Gerekçe şeridi için segment genişlikleri (0-1, skorun tamamına oranla).
/// NaN/sonsuz/<=0 elenir, en büyük [top] pay alınır; toplam 1'i aşarsa normalize edilir.
List<double> reasonStripShares(Iterable<double> shares, {int top = 3}) {
  final valid = shares.where((s) => s.isFinite && s > 0).toList()
    ..sort((a, b) => b.compareTo(a));
  final picked = valid.take(top).toList();
  final sum = picked.fold<double>(0, (a, b) => a + b);
  if (sum <= 0) return const [];
  if (sum <= 1) return picked;
  return [for (final s in picked) s / sum];
}

/// Segment renkleri (büyükten küçüğe); gerekçe panelindeki çubuklar aynı renkleri kullanır.
List<Color> reasonStripColors(TiniTokens t) => [
  TiniVote.efsaneStart,
  TiniTokens.pink,
  t.muted2,
];

/// 4 px'lik segmentli gerekçe şeridi: segment genişliği = pay; kalan iz rengidir.
/// Dekoratiftir (okuyucuya gizli); bilgi gerekçe metninde de vardır.
class ReasonStrip extends StatelessWidget {
  const ReasonStrip({super.key, required this.shares});
  final List<double> shares;

  @override
  Widget build(BuildContext context) {
    if (shares.isEmpty) return const SizedBox.shrink();
    final t = TiniTokens.of(context);
    final colors = reasonStripColors(t);
    return ExcludeSemantics(
      child: LayoutBuilder(
        builder: (context, constraints) {
          if (!constraints.hasBoundedWidth) return const SizedBox.shrink();
          final w = constraints.maxWidth;
          return ClipRRect(
            borderRadius: BorderRadius.circular(TiniTokens.rPill),
            child: Container(
              key: const ValueKey('reason-strip'),
              width: w,
              height: TiniTokens.reasonStripHeight,
              color: t.line,
              alignment: Alignment.centerLeft,
              child: Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  for (var i = 0; i < shares.length && i < colors.length; i++)
                    Container(
                      key: ValueKey('reason-strip-seg-$i'),
                      width: w * shares[i].clamp(0.0, 1.0),
                      height: TiniTokens.reasonStripHeight,
                      color: colors[i],
                    ),
                ],
              ),
            ),
          );
        },
      ),
    );
  }
}
