import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/semantics.dart' show CustomSemanticsAction;
import 'package:url_launcher/url_launcher.dart';

import '../../api.dart';
import '../../app_state.dart';
import '../../preview_player.dart';
import '../../strings.dart';
import '../../theme/cosmic_colors.dart';
import '../../theme/tini_tokens.dart';
import '../../widgets/info_sheet.dart';
import '../../widgets/like_button.dart';
import '../../widgets/preview_widgets.dart';
import '../../widgets/studio.dart';
import 'tini_cover.dart';

const _tabular = [FontFeature.tabularFigures()];

/// Parça Spotify'da aranır: uygulama kuruluysa uygulamada, değilse web'de açılır.
Future<void> openInSpotify(String title, String artist) async {
  final q = Uri.encodeComponent('$title $artist'.trim());
  try {
    if (await launchUrl(
      Uri.parse('spotify:search:$q'),
      mode: LaunchMode.externalApplication,
    )) {
      return;
    }
  } catch (_) {}
  try {
    await launchUrl(
      Uri.parse('https://open.spotify.com/search/$q'),
      mode: LaunchMode.externalApplication,
    );
  } catch (_) {}
}

class RatingTopBar extends StatelessWidget {
  const RatingTopBar({
    super.key,
    required this.state,
    required this.canUndo,
    required this.onUndo,
    required this.autoplay,
    required this.onAutoplay,
    required this.onSearch,
    required this.onLater,
  });
  final AppState state;
  final bool canUndo;
  final VoidCallback onUndo;
  final bool autoplay;
  final VoidCallback onAutoplay;
  final VoidCallback onSearch;
  final VoidCallback onLater;

  @override
  Widget build(BuildContext context) {
    final c = TiniCosmicColors.of(context);
    final theme = Theme.of(context);
    final total = state.total;
    final label = state.unlocked
        ? TiniStrings.levelProgress(
            state.level,
            state.inLevel,
            tourVotes,
            total,
          )
        : TiniStrings.tourProgress(total, tourVotes);
    return SizedBox(
      height: 48,
      child: Row(
        children: [
          Expanded(
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                FittedBox(
                  fit: BoxFit.scaleDown,
                  alignment: Alignment.centerLeft,
                  child: Text(
                    label,
                    style: theme.textTheme.labelMedium?.copyWith(
                      fontFeatures: _tabular,
                    ),
                  ),
                ),
                const SizedBox(height: 4),
                TweenAnimationBuilder<double>(
                  key: ValueKey(state.level),
                  tween: Tween(begin: 0, end: state.inLevel / tourVotes),
                  duration: const Duration(milliseconds: 300),
                  curve: Curves.easeOutCubic,
                  builder: (_, v, _) => ClipRRect(
                    borderRadius: BorderRadius.circular(TiniTokens.rPill),
                    child: Container(
                      height: 4,
                      color: c.raised,
                      alignment: Alignment.centerLeft,
                      child: FractionallySizedBox(
                        key: const ValueKey('level-progress'),
                        widthFactor: v.clamp(0.0, 1.0),
                        child: const DecoratedBox(
                          decoration: BoxDecoration(
                            gradient: TiniTokens.brandGradient,
                          ),
                          child: SizedBox.expand(),
                        ),
                      ),
                    ),
                  ),
                ),
              ],
            ),
          ),
          const SizedBox(width: 8),
          StudioIconButton(
            key: const ValueKey('toggle-autoplay'),
            onPressed: onAutoplay,
            selected: autoplay,
            icon: Icons.volume_off_rounded,
            selectedIcon: Icons.volume_up_rounded,
            tooltip: autoplay
                ? TiniStrings.autoplayOn
                : TiniStrings.autoplayOff,
          ),
          const SizedBox(width: 6),
          StudioIconButton(
            key: const ValueKey('open-search'),
            onPressed: onSearch,
            icon: Icons.search_rounded,
            tooltip: TiniStrings.searchSong,
          ),
          const SizedBox(width: 6),
          StudioIconButton(
            key: const ValueKey('open-later'),
            onPressed: onLater,
            icon: Icons.bookmark_border_rounded,
            selectedIcon: Icons.bookmark_rounded,
            tooltip: TiniStrings.listenLater,
          ),
          const SizedBox(width: 6),
          StudioIconButton(
            onPressed: canUndo ? onUndo : null,
            icon: Icons.undo_rounded,
            tooltip: TiniStrings.undo,
          ),
        ],
      ),
    );
  }
}

class RatingSwipeCard extends StatefulWidget {
  const RatingSwipeCard({
    super.key,
    required this.api,
    required this.item,
    required this.color,
    required this.enabled,
    required this.peek,
    required this.onPeeked,
    required this.onLater,
    required this.onSkip,
    this.behind = const [],
  });
  final Api api;
  final QueueItem item;
  final List<QueueItem> behind;
  final Color color;
  final bool enabled;
  final bool peek;
  final VoidCallback onPeeked;
  final VoidCallback onLater;
  final VoidCallback onSkip;

  @override
  State<RatingSwipeCard> createState() => RatingSwipeCardState();
}

class RatingSwipeCardState extends State<RatingSwipeCard>
    with SingleTickerProviderStateMixin {
  final _dx = ValueNotifier<double>(0);
  late final AnimationController _ctl = AnimationController(vsync: this);
  Animation<double>? _anim;
  bool _crossed = false;
  double _width = 300;

  double get _threshold => _width * 0.28;

  @override
  void initState() {
    super.initState();
    _ctl.addListener(() {
      final a = _anim;
      if (a != null) _dx.value = a.value;
    });
    if (widget.peek) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (!mounted) return;
        widget.onPeeked();
        _anim = TweenSequence<double>([
          TweenSequenceItem(tween: Tween(begin: 0.0, end: 14.0), weight: 1),
          TweenSequenceItem(tween: Tween(begin: 14.0, end: -14.0), weight: 2),
          TweenSequenceItem(tween: Tween(begin: -14.0, end: 0.0), weight: 1),
        ]).chain(CurveTween(curve: Curves.easeInOut)).animate(_ctl);
        _ctl.duration = const Duration(milliseconds: 600);
        _ctl.forward(from: 0);
      });
    }
  }

  @override
  void dispose() {
    // Kart gidince (oy, geçiş) bu şarkının önizlemesi de susar; ağaç kilitliyken bildirim atılmaz.
    final preview = PreviewController.instance;
    if (preview.key == 'vote-${widget.item.track}') {
      scheduleMicrotask(preview.stop);
    }
    _ctl.dispose();
    _dx.dispose();
    super.dispose();
  }

  void _snapBack() {
    if (!mounted) return;
    _anim = Tween(
      begin: _dx.value,
      end: 0.0,
    ).chain(CurveTween(curve: Curves.easeOutCubic)).animate(_ctl);
    _ctl.duration = const Duration(milliseconds: 180);
    _ctl.forward(from: 0);
  }

  void _update(DragUpdateDetails d) {
    if (!widget.enabled) return;
    _ctl.stop();
    _dx.value += d.delta.dx;
    final over = _dx.value.abs() >= _threshold;
    if (over && !_crossed) Haptics.light();
    _crossed = over;
  }

  void _end(DragEndDetails d) {
    final v = d.velocity.pixelsPerSecond.dx;
    final dx = _dx.value;
    final fling = v.abs() > 900 && dx.abs() > 20 && v.sign == dx.sign;
    _crossed = false;
    if (widget.enabled && (dx.abs() >= _threshold || fling)) {
      if (dx > 0) {
        widget.onLater();
      } else {
        widget.onSkip();
      }
    }
    _snapBack();
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final c = TiniCosmicColors.of(context);
    final item = widget.item;
    return LayoutBuilder(
      builder: (context, box) {
        _width = box.maxWidth;
        final compact = box.maxHeight < 250;
        return Semantics(
          customSemanticsActions: widget.enabled
              ? {
                  const CustomSemanticsAction(label: TiniStrings.listenLater):
                      widget.onLater,
                  const CustomSemanticsAction(label: TiniStrings.skipAction):
                      widget.onSkip,
                }
              : const {},
          child: GestureDetector(
            behavior: HitTestBehavior.opaque,
            onHorizontalDragUpdate: _update,
            onHorizontalDragEnd: _end,
            onHorizontalDragCancel: _snapBack,
            child: ValueListenableBuilder<double>(
              valueListenable: _dx,
              builder: (context, dx, child) => Transform(
                alignment: Alignment.bottomCenter,
                transform: Matrix4.identity()
                  ..translateByDouble(dx, 0, 0, 1)
                  ..rotateZ(dx / _width * 0.12),
                child: Stack(
                  children: [
                    child!,
                    if (dx.abs() > 20)
                      Positioned.fill(
                        child: IgnorePointer(
                          child: _SwipeOverlay(
                            right: dx > 0,
                            strength: ((dx.abs() - 20) / _threshold).clamp(
                              0.0,
                              1.0,
                            ),
                            style: dx > 0 ? c.votes[4]! : c.skip,
                            label: dx > 0 ? 'SONRA DİNLE' : 'DİNLEMEDİM · GEÇ',
                          ),
                        ),
                      ),
                  ],
                ),
              ),
              child: Padding(
                padding: const EdgeInsets.symmetric(horizontal: 14),
                child: Column(
                  children: [
                    Flexible(
                      child: Center(
                        child: AspectRatio(
                          aspectRatio: 1,
                          child: LayoutBuilder(
                            builder: (_, b) => Stack(
                              clipBehavior: Clip.none,
                              children: [
                                // Art arda dizilmiş sıradaki kartlar: hafif eğik, soluk.
                                for (final (i, g)
                                    in widget.behind.indexed.toList().reversed)
                                  Positioned.fill(
                                    child: Opacity(
                                      opacity: i == 0 ? 0.6 : 0.35,
                                      child: Transform.rotate(
                                        angle:
                                            (i == 0 ? -1 : 1) *
                                            (i == 0 ? 0.075 : 0.055),
                                        child: Transform.translate(
                                          offset: Offset(0, 10.0 * (i + 1)),
                                          child: TiniCover(
                                            key: ValueKey('behind-${g.track}'),
                                            seed: '${g.title}|${g.artistLine}',
                                            url: g.image,
                                            size: b.biggest.shortestSide,
                                            radius: TiniTokens.rSheet,
                                          ),
                                        ),
                                      ),
                                    ),
                                  ),
                                TiniCover(
                                  seed: '${item.title}|${item.artistLine}',
                                  url: item.image,
                                  size: b.biggest.shortestSide,
                                  radius: TiniTokens.rSheet,
                                ),
                                Positioned(
                                  top: 6,
                                  right: 6,
                                  child: LikeButton(
                                    api: widget.api,
                                    track: item.track,
                                    liked: item.liked,
                                    overlay: true,
                                    onChanged: (v) => item.liked = v,
                                  ),
                                ),
                              ],
                            ),
                          ),
                        ),
                      ),
                    ),
                    const SizedBox(height: 10),
                    Text(
                      item.title,
                      textAlign: TextAlign.center,
                      maxLines: compact ? 1 : 2,
                      overflow: TextOverflow.ellipsis,
                      style: studioTitle(
                        context,
                        base: theme.textTheme.titleLarge,
                      ),
                    ),
                    Text(
                      item.artistLine,
                      textAlign: TextAlign.center,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: theme.textTheme.bodyMedium?.copyWith(
                        color: theme.colorScheme.onSurfaceVariant,
                      ),
                    ),
                    if (item.source == 'suggested' && !compact)
                      Padding(
                        padding: const EdgeInsets.only(top: 4),
                        child: Text(
                          item.reasonSeed != null
                              ? "${item.reasonSeed}'i sevdiğin için"
                              : 'Senin için önerildi',
                          key: const ValueKey('source-badge'),
                          textAlign: TextAlign.center,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: theme.textTheme.labelMedium?.copyWith(
                            color: c.primary,
                          ),
                        ),
                      ),
                    if (item.isDiscovery && !compact)
                      Padding(
                        padding: const EdgeInsets.only(top: 4),
                        child: InkWell(
                          key: const ValueKey('discovery-badge'),
                          borderRadius: BorderRadius.circular(8),
                          onTap: () => showTiniInfoSheet(
                            context,
                            title: TiniStrings.discoveryInfoTitle,
                            body: TiniStrings.discoveryInfoBody(
                              item.coverageSub == null
                                  ? null
                                  : TiniStrings.subGenreLabel(
                                      item.coverageSub!,
                                    ),
                              joker: item.source == 'joker',
                            ),
                          ),
                          child: Padding(
                            padding: const EdgeInsets.symmetric(
                              horizontal: 8,
                              vertical: 4,
                            ),
                            child: Row(
                              mainAxisSize: MainAxisSize.min,
                              children: [
                                Flexible(
                                  child: Text(
                                    [
                                      item.source == 'joker'
                                          ? TiniStrings.discoveryJoker
                                          : TiniStrings.discoveryProbe,
                                      if (item.coverageSub != null)
                                        TiniStrings.subGenreLabel(
                                          item.coverageSub!,
                                        ),
                                    ].join(' · '),
                                    maxLines: 1,
                                    overflow: TextOverflow.ellipsis,
                                    style: theme.textTheme.labelMedium
                                        ?.copyWith(color: c.primary),
                                  ),
                                ),
                                const SizedBox(width: 4),
                                Icon(
                                  Icons.info_outline,
                                  size: 14,
                                  color: c.primary,
                                ),
                              ],
                            ),
                          ),
                        ),
                      ),
                    const SizedBox(height: 10),
                    PreviewClip(
                      api: widget.api,
                      previewKey: 'vote-${item.track}',
                      trackId: item.track,
                      title: item.title,
                      artist: item.artistLine,
                      image: item.image,
                      source: switch (item.source) {
                        'suggested' => 'Öneri',
                        'probe' => TiniStrings.discoveryProbe,
                        'joker' => TiniStrings.discoveryJoker,
                        _ => null,
                      },
                      onOpenExternal: () =>
                          openInSpotify(item.title, item.artistLine),
                    ),
                  ],
                ),
              ),
            ),
          ),
        );
      },
    );
  }
}

class _SwipeOverlay extends StatelessWidget {
  const _SwipeOverlay({
    required this.right,
    required this.strength,
    required this.style,
    required this.label,
  });
  final bool right;
  final double strength;
  final VoteStyle style;
  final String label;

  @override
  Widget build(BuildContext context) {
    // Renkler sağda "İyi" kademesinin stilinden gelir (yalnızca renk; sağ kaydırma oy vermez); sol: nötr gri.
    final base = style.fill;
    return Container(
      decoration: BoxDecoration(
        color: base.withValues(alpha: 0.35 + 0.5 * strength),
        borderRadius: BorderRadius.circular(24),
        border: Border.all(color: style.border, width: 2),
      ),
      alignment: Alignment.center,
      child: Opacity(
        opacity: 0.4 + 0.6 * strength,
        child: Text(
          label,
          style: Theme.of(context).textTheme.titleLarge?.copyWith(
            color: style.fg,
            fontWeight: FontWeight.w800,
            letterSpacing: 1,
          ),
        ),
      ),
    );
  }
}
