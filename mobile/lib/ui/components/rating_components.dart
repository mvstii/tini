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
    final progress = state.levelProgress;
    // Başlangıç turunda sayaç kalır (kilit açma eşiği); açıldıktan sonra yalnız seviye.
    final label = state.unlocked
        ? TiniStrings.levelLabel(progress.level)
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
                  tween: Tween(begin: 0, end: progress.fraction),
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

/// Az önce oylanan/geçilen kartın görsel "hayaleti": kuyruktan çoktan çıkmıştır, yalnız
/// uçarak çıkış animasyonu için çizilir. [seq] hayaleti doğru karta bağlar.
class RatingLeaving {
  const RatingLeaving({
    required this.item,
    required this.vote,
    required this.later,
    required this.startDx,
    required this.seq,
  });
  final QueueItem item;
  final int? vote;
  final bool later;
  final double startDx;
  final int seq;

  /// 1-3 ve "Dinlemedim" sola, 4-6 ve "Sonra dinle" sağa uçar.
  bool get toRight => later || (vote != null && vote! >= 4);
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
    this.leaving,
    this.onLeft,
    this.onRelease,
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

  /// Önceki kartın çıkış hayaleti (null: yok); bitince [onLeft] seq ile çağrılır.
  final RatingLeaving? leaving;
  final ValueChanged<int>? onLeft;

  /// Kaydırma bırakıldığında (oy yazılacaksa) bırakılan dx; hayalet buradan başlar.
  final ValueChanged<double>? onRelease;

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

  /// Kart bir çıkışın hemen ardından yaratıldıysa arka pozdan yükselir.
  late final bool _rises = widget.leaving != null;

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
      widget.onRelease?.call(dx);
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
                            label: dx > 0 ? TiniStrings.listenLaterCaps : TiniStrings.skipActionCaps,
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
                                _rises
                                    ? TweenAnimationBuilder<double>(
                                        key: ValueKey('rise-${item.track}'),
                                        tween: Tween(begin: 0, end: 1),
                                        duration: TiniVote.rise,
                                        curve: Curves.easeOutCubic,
                                        builder: (_, t, child) => Opacity(
                                          opacity: 0.6 + 0.4 * t,
                                          child: Transform.rotate(
                                            angle: -0.075 * (1 - t),
                                            child: Transform.translate(
                                              offset: Offset(0, 10 * (1 - t)),
                                              child: child,
                                            ),
                                          ),
                                        ),
                                        child: TiniCover(
                                          seed: '${item.title}|${item.artistLine}',
                                          url: item.image,
                                          size: b.biggest.shortestSide,
                                          radius: TiniTokens.rSheet,
                                        ),
                                      )
                                    : TiniCover(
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
                                if (widget.leaving case final l?)
                                  Positioned.fill(
                                    child: IgnorePointer(
                                      child: ExcludeSemantics(
                                        child: _LeavingCover(
                                          key: ValueKey('leaving-${l.seq}'),
                                          leaving: l,
                                          width: _width,
                                          size: b.biggest.shortestSide,
                                          onLeft: widget.onLeft,
                                        ),
                                      ),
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
                          borderRadius: BorderRadius.circular(TiniTokens.rCoverSmall),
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

/// Oylanan kartın kapağı: oy rengiyle kısa flaş verip yönüne uçar. Yalnız görseldir.
class _LeavingCover extends StatefulWidget {
  const _LeavingCover({
    super.key,
    required this.leaving,
    required this.width,
    required this.size,
    required this.onLeft,
  });
  final RatingLeaving leaving;
  final double width;
  final double size;
  final ValueChanged<int>? onLeft;

  @override
  State<_LeavingCover> createState() => _LeavingCoverState();
}

class _LeavingCoverState extends State<_LeavingCover>
    with SingleTickerProviderStateMixin {
  late final AnimationController _ctl =
      AnimationController(vsync: this, duration: TiniVote.exit);

  @override
  void initState() {
    super.initState();
    _ctl.addStatusListener((s) {
      if (s == AnimationStatus.completed) {
        widget.onLeft?.call(widget.leaving.seq);
      }
    });
    _ctl.forward();
  }

  @override
  void dispose() {
    _ctl.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final c = TiniCosmicColors.of(context);
    final l = widget.leaving;
    final VoteStyle style;
    final String label;
    if (l.later) {
      style = c.votes[4]!;
      label = TiniStrings.listenLaterCaps;
    } else if (l.vote == null) {
      style = c.skip;
      label = TiniStrings.skipActionCaps;
    } else {
      style = c.votes[l.vote!]!;
      label = style.label;
    }
    final end = (l.toRight ? 1 : -1) * 1.3 * widget.width;
    final flashIn = (TiniVote.flash.inMilliseconds / TiniVote.exit.inMilliseconds)
        .clamp(0.0, 1.0);
    return AnimatedBuilder(
      animation: _ctl,
      builder: (context, _) {
        final t = _ctl.value;
        final dx = l.startDx + (end - l.startDx) * Curves.easeIn.transform(t);
        final strength = (t / flashIn).clamp(0.0, 1.0);
        final fade = t < 0.6 ? 1.0 : (1 - (t - 0.6) / 0.4).clamp(0.0, 1.0);
        return Transform(
          alignment: Alignment.bottomCenter,
          transform: Matrix4.identity()
            ..translateByDouble(dx, 0, 0, 1)
            ..rotateZ(dx / widget.width * 0.12),
          child: Stack(
            fit: StackFit.expand,
            children: [
              TiniCover(
                seed: '${l.item.title}|${l.item.artistLine}',
                url: l.item.image,
                size: widget.size,
                radius: TiniTokens.rSheet,
              ),
              Opacity(
                opacity: fade,
                child: _SwipeOverlay(
                  right: l.toRight,
                  strength: strength,
                  style: style,
                  label: label,
                ),
              ),
            ],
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
        borderRadius: BorderRadius.circular(TiniTokens.rXl),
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
