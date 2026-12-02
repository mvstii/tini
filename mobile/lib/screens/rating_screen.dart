import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';

import '../api.dart';
import '../app_state.dart';
import '../preview_player.dart';
import '../queue_controller.dart';
import '../strings.dart';
import '../vote_outbox.dart';
import '../theme/cosmic_colors.dart';
import '../theme/tini_tokens.dart';
import '../widgets/info_sheet.dart';
import '../ui/components/components.dart';
export '../ui/components/rating_components.dart' show openInSpotify;
import '../widgets/studio.dart';
import 'list_screen.dart';
import 'tracks_screen.dart';

export '../app_state.dart' show tourVotes;

/// Sunucudaki (İngilizce) kademe adları; geçmiş ekranı kullanır.
const voteLabels = <int, String>{
  1: 'Awful',
  2: 'Bad',
  3: 'Meh',
  4: 'Good',
  5: 'Great',
  6: 'Amazing',
};

class RatingScreen extends StatefulWidget {
  const RatingScreen({
    super.key,
    required this.api,
    this.state,
    this.onLogout,
    this.onOpenRecommendations,
    this.onOpenProfile,
    this.bottomInset = 0,
  });
  final Api api;

  /// Kabuk tarafından paylaşılan durum; verilmezse ekran kendi durumunu kurar.
  final AppState? state;
  final VoidCallback? onLogout;

  /// Profil kurulunca çağrılır (kabukta Öneriler sekmesi); yoksa keşif listesi açılır.
  final VoidCallback? onOpenRecommendations;

  /// Profil kurulduktan sonra çağrılır (kabukta Profil sekmesi); yoksa [onOpenRecommendations]
  /// ya da keşif listesi açılır.
  final VoidCallback? onOpenProfile;

  /// Alttaki yüzen menünün kapladığı yükseklik.
  final double bottomInset;

  @override
  State<RatingScreen> createState() => _RatingScreenState();
}

/// Geri alınabilir tek adım. Oy olayı silinmez; geri alınan kart yeniden gösterilir ve
/// verilecek yeni oy, yeni bir olay olarak öncekinin yerini alır.
class _Step {
  _Step(this.item, this.vote, {this.later = false, this.prevVote});
  final QueueItem item;
  final int? vote; // null: Unheard (later değilse)
  final bool later; // "Sonra dinle" listesine eklendi

  /// Bu adımdan önceki güncel oy (bilinmiyorsa null). Geri alınca yeni bir olay olarak yazılır.
  final int? prevVote;
}

class _RatingScreenState extends State<RatingScreen> {
  late final AppState _state = widget.state ?? AppState(widget.api);
  // Kuyruğun tek sahibi: kartlar, doldurma, geri çekilme (tohum denetleyicide).
  late final QueueController _queue = QueueController(
    ApiQueueBackend(widget.api),
    onUnauthorized: _logout,
    isPending: widget.api.outbox.hasPending,
  );
  // Oy/“sonra dinle” yazımları kalıcı giden kutusundan, sırayla gider; ekran yanıtı beklemez.
  VoteOutbox get _outbox => widget.api.outbox;
  final List<_Step> _history = [];
  bool _loading = true; // oturum durumu (_state.load) yükleniyor
  // Yalnız geri alma yazımı ve profil kurma sırasında oy girişini kilitler.
  bool _busy = false;

  /// Ekrandan çıkıldıktan sonra biten yazım, kendi sahibi olduğumuz durumu kullanmamalı.
  bool get _stateAlive => widget.state != null || mounted;
  bool _peekPending = true;
  String? _error;
  // Oy anı görseli: kuyruk/gönderimden bağımsız, yalnız çizim. Reduce-motion'da hiç kurulmaz.
  RatingLeaving? _leaving;
  int? _pulse;
  double? _releaseDx;
  int _seq = 0;
  int? _autoplayed; // otomatik çalma en son bu parça için tetiklendi

  QueueItem? get _current => _queue.current;

  @override
  void initState() {
    super.initState();
    _state.addListener(_onState);
    _queue.addListener(_onState);
    _outbox.addListener(
      _onState,
    ); // bekleyen yazım değişince geri al düğmesi güncellenir
    PreviewController.autoplay.addListener(_onState);
    _loadAutoplay();
    _init();
  }

  void _logout() {
    if (!mounted) return;
    if (Navigator.of(context).canPop()) Navigator.of(context).pop();
    widget.onLogout?.call();
  }

  static const _autoplayKey = 'preview_autoplay';

  Future<void> _loadAutoplay() async {
    try {
      final v = await const FlutterSecureStorage().read(key: _autoplayKey);
      PreviewController.autoplay.value = v == '1';
    } catch (_) {}
  }

  void _toggleAutoplay() {
    final on = !PreviewController.autoplay.value;
    PreviewController.autoplay.value = on;
    if (!on) PreviewController.instance.stop();
    unawaited(
      const FlutterSecureStorage()
          .write(key: _autoplayKey, value: on ? '1' : '0')
          .catchError((_) {}),
    );
  }

  /// Otomatik çalma açıkken üstteki kart değişince önizlemesi kendiliğinden başlar.
  void _maybeAutoplay() {
    final item = _current;
    if (!PreviewController.autoplay.value || item == null || _busy) return;
    if (_autoplayed == item.track) return;
    _autoplayed = item.track;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted || _current?.track != item.track) return;
      PreviewController.instance.toggle(
        'vote-${item.track}',
        () => widget.api.previewUrl(trackId: item.track),
        meta: PreviewMeta(
          title: item.title,
          artist: item.artistLine,
          image: item.image,
          track: item.track,
        ),
      );
    });
  }

  @override
  void dispose() {
    _state.removeListener(_onState);
    _queue.removeListener(_onState);
    _outbox.removeListener(_onState);
    _queue.dispose();
    PreviewController.autoplay.removeListener(_onState);
    if (widget.state == null) _state.dispose();
    super.dispose();
  }

  void _onState() {
    if (!mounted) return;
    setState(() {});
    // Tab çubuğundaki rozet: kuyrukta bekleyen şarkı sayısı (kabuk AppState'ten okur).
    _state.setPendingVotes(_queue.cards.length);
    _maybeAutoplay(); // kart/otomatik çalma değişimine olay olarak tepki (build içinde değil)
  }

  Future<void> _guard(Future<void> Function() action) async {
    try {
      await action();
    } on ApiException catch (e) {
      if (e.status == 401) {
        if (mounted && Navigator.of(context).canPop()) {
          Navigator.of(context).pop();
        }
        return widget.onLogout?.call();
      }
      Haptics.warn();
      if (mounted) setState(() => _error = e.message);
    } catch (_) {
      Haptics.warn();
      if (mounted) setState(() => _error = TiniStrings.unreachable);
    }
  }

  Future<void> _init() async {
    setState(() {
      _loading = true;
      _error = null;
    });
    await _guard(() => _state.load());
    if (mounted) setState(() => _loading = false);
    await _outbox.ready; // diskteki bekleyen oylar, gelen kartlardan elenebilsin
    if (!mounted) return;
    // Kuyruk durumu denetleyiciden çizilir; başlatma ekranı bekletmez.
    unawaited(_queue.start());
  }

  /// Kart hemen çıkar; oy önce cihazdaki giden kutusuna yazılır, sunucuya sırayla gider.
  /// Geçici hatada (çevrimdışı, uyuyan sunucu) kart GERİ GELMEZ: oy kutuda bekler. Yalnız
  /// kalıcı hatada (sunucu oyu reddetti) kart kuyruğa geri döner.
  void _answer(int? vote) {
    final item = _current;
    if (item == null || _busy || _state.forced != UiState.normal) return;
    if (_outbox.isFull) return _outboxFull();
    final prev = _state.votes[item.track];
    _queue.pop();
    _startLeaving(item, vote, later: false);
    _outbox.add(
      vote != null ? OutboxKind.vote : OutboxKind.unheard,
      item.track,
      vote: vote,
      source: item.sourceLabel,
      onDone: (outcome, {predicted}) {
        if (outcome == OutboxOutcome.dropped) return _rejected(item);
        if (_stateAlive) {
          if (vote != null) {
            _state.recordVote(item, vote);
          } else {
            _state.recordUnheard();
          }
        }
        _history.add(_Step(item, vote, prevVote: prev));
        final p = predicted;
        if (vote != null && p != null && mounted) {
          ScaffoldMessenger.of(context)
            ..clearSnackBars()
            ..showSnackBar(
              SnackBar(
                content: Text(TiniStrings.predictionResult(p, vote)),
                duration: const Duration(seconds: 2),
              ),
            );
        }
      },
    );
  }

  void _outboxFull() {
    Haptics.warn();
    setState(() => _error = TiniStrings.outboxFull);
  }

  /// Sunucu işi kalıcı olarak reddetti: kart geri gelir, kullanıcıya bildirilir.
  void _rejected(QueueItem item) {
    Haptics.warn();
    if (!mounted) return;
    setState(() {
      if (_leaving?.item == item) {
        _leaving = null;
        _pulse = null;
      }
      _error = TiniStrings.voteDropped;
    });
    _queue.putBack(item);
  }

  /// Kuyruk `pop()`'tan sonra çağrılır; görsel hayaleti ve düğme vurgusunu kurar (reduce-motion'da
  /// yalnız hata temizlenir). Oy gönderimini hiçbir şekilde beklemez/geciktirmez.
  void _startLeaving(QueueItem item, int? vote, {required bool later}) {
    final dx = _releaseDx ?? 0;
    _releaseDx = null;
    // Hayalet yeni kartın üstünde çizilir; sıradaki kart yoksa (son kart) kurulmaz, takılı kalmasın.
    final animate = !MediaQuery.disableAnimationsOf(context) && _current != null;
    setState(() {
      _error = null;
      _leaving = null;
      _pulse = null;
      if (animate) {
        _leaving = RatingLeaving(
          item: item,
          vote: vote,
          later: later,
          startDx: dx,
          seq: ++_seq,
        );
        _pulse = vote;
      }
    });
  }

  void _onLeft(int seq) {
    if (!mounted || seq != _leaving?.seq) return;
    setState(() {
      _leaving = null;
      _pulse = null;
    });
  }

  /// Sağa kaydırma: parça "Sonra dinle" listesine girer, kuyruktan çıkar.
  void _later() {
    final item = _current;
    if (item == null || _busy || _state.forced != UiState.normal) return;
    if (_outbox.isFull) return _outboxFull();
    _queue.pop();
    _startLeaving(item, null, later: true);
    _outbox.add(
      OutboxKind.later,
      item.track,
      onDone: (outcome, {predicted}) {
        if (outcome == OutboxOutcome.dropped) return _rejected(item);
        _history.add(_Step(item, null, later: true));
        if (!mounted) return;
        Haptics.success();
        ScaffoldMessenger.of(context)
          ..clearSnackBars()
          ..showSnackBar(
            const SnackBar(
              content: Text(TiniStrings.laterAdded),
              duration: Duration(seconds: 2),
            ),
          );
      },
    );
  }

  /// Geri al: kart kuyruğa döner. Parça daha önce oylanmışsa önceki oy yeni bir olay olarak
  /// yazılır (olay silinmez; güncel oy son olaydır). İlk kez oylanan parçada sunucudaki oy,
  /// kullanıcı yeniden oylayana kadar kalır (oyu temizleme olayı yok).
  Future<void> _undo() async {
    // Bekleyen yazım varken geri alma kapalı: sıra ve geçmiş tutarlı kalır.
    if (_history.isEmpty || _busy || _outbox.busy) return;
    Haptics.select();
    final step = _history.removeLast();
    if (step.later) {
      unawaited(widget.api.removeLater(step.item.track).catchError((_) {}));
    }
    _queue.putBack(step.item);
    if (_leaving != null || _pulse != null) {
      setState(() {
        _leaving = null;
        _pulse = null;
      });
    }
    final prev = step.prevVote;
    final cur = step.vote;
    if (step.later || cur == null || prev == null || prev == cur) return;
    setState(
      () => _busy = true,
    ); // geri yazma bitmeden yeni oy gitmesin (sıra bozulmasın)
    // Önceki oy giden kutusuna `revert` olarak girer; boşalmayı (ya da geçici hatada durmayı) bekler.
    final queued = _outbox.add(
      OutboxKind.revert,
      step.item.track,
      vote: prev,
      onDone: (outcome, {predicted}) {
        if (outcome != OutboxOutcome.sent || !_stateAlive) return;
        _state.recordChange(
          HistoryItem(
            step.item.track,
            cur,
            step.item.title,
            step.item.artists,
            step.item.image,
          ),
          prev,
        );
      },
    );
    if (!queued) {
      _outboxFull();
    } else {
      await _outbox.drainOrHalt();
    }
    if (mounted) setState(() => _busy = false);
  }

  /// Keşif listesine geçer (kabukta Öneriler sekmesi; yoksa liste ekranı).
  void _openDiscover() {
    final open = widget.onOpenRecommendations;
    if (open != null) return open();
    Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => ListScreen(api: widget.api, onLogout: widget.onLogout),
      ),
    );
  }

  Future<void> _buildProfile() async {
    setState(() {
      _busy = true;
      _error = null;
    });
    // Profil, bekleyen oyları da içersin; çevrimdışıyken sonsuz beklenmez.
    await _outbox.drainOrHalt();
    if (_outbox.pending > 0 && mounted) {
      setState(() => _error = TiniStrings.profileWithPending(_outbox.pending));
    }
    await _guard(() async {
      await widget.api.rebuildProfile();
      if (!mounted) return;
      Haptics.success();
      _state.markProfileBuilt();
      final open = widget.onOpenProfile ?? widget.onOpenRecommendations;
      if (open != null) return open();
      // Profil hazır: keşif listesine geç (oylamaya geri dönülebilir).
      await Navigator.of(context).push(
        MaterialPageRoute<void>(
          builder: (_) =>
              ListScreen(api: widget.api, onLogout: widget.onLogout),
        ),
      );
    });
    if (mounted) setState(() => _busy = false);
  }

  @override
  Widget build(BuildContext context) {
    final c = TiniCosmicColors.of(context);
    final canVote =
        !_busy &&
        !_loading &&
        _current != null &&
        _state.forced == UiState.normal;
    return Scaffold(
      backgroundColor: Colors.transparent,
      body: SafeArea(
        bottom: false,
        child: Padding(
          padding: EdgeInsets.fromLTRB(
            TiniTokens.listMargin,
            0,
            TiniTokens.listMargin,
            widget.bottomInset + 12,
          ),
          child: Column(
            children: [
              RatingTopBar(
                state: _state,
                canUndo: _history.isNotEmpty && !_busy && !_outbox.busy,
                onUndo: _undo,
                autoplay: PreviewController.autoplay.value,
                onAutoplay: _toggleAutoplay,
                onSearch: () => Navigator.of(context).push(
                  MaterialPageRoute<void>(
                    builder: (_) => SearchScreen(api: widget.api),
                  ),
                ),
                onLater: () => Navigator.of(context).push(
                  MaterialPageRoute<void>(
                    builder: (_) => LaterScreen(api: widget.api),
                  ),
                ),
              ),
              AnimatedSize(
                duration: const Duration(milliseconds: 220),
                curve: Curves.easeOutCubic,
                alignment: Alignment.topCenter,
                child: Column(
                  children: [
                    if (_state.unlocked)
                      _ProfileBand(
                        built: _state.profileBuilt,
                        busy: _busy,
                        onBuild: _buildProfile,
                      ),
                    // Profil/özet yüklenemediyse seviye 0 görünür; ortak hata notu + yeniden deneme.
                    if (_error != null && (_current != null || !_state.loaded))
                      Padding(
                        padding: const EdgeInsets.only(top: 4),
                        child: StateNote.error(
                          _error!,
                          onRetry: _state.loaded || _loading ? null : _init,
                        ),
                      ),
                  ],
                ),
              ),
              const SizedBox(height: 8),
              Expanded(child: _cardArea(c, canVote)),
              const SizedBox(height: 12),
              // Kayıt sürerken dokunma kapalı ama düğmeler solmaz (her oyda titreme olmasın).
              Opacity(
                opacity:
                    _loading ||
                        _current == null ||
                        _state.forced != UiState.normal
                    ? 0.45
                    : 1,
                child: VoteRow(
                  enabled: canVote,
                  showLabels: true,
                  pulse: _pulse,
                  onVote: _answer,
                ),
              ),
              const SizedBox(height: 12),
              Row(
                children: [
                  Expanded(
                    child: UnheardButton(
                      onTap: canVote ? () => _answer(null) : null,
                    ),
                  ),
                  const InfoIconButton(
                    title: TiniStrings.unheardInfoTitle,
                    body: TiniStrings.unheardInfoBody,
                  ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _cardArea(TiniCosmicColors c, bool canVote) {
    final forced = _state.forced;
    final item = _current;
    if (forced == UiState.loading || _loading) {
      return _SkeletonCard(color: c.card);
    }
    if (forced == UiState.error) {
      return _MessageCard(
        color: c.card,
        icon: Icons.cloud_off_rounded,
        text: TiniStrings.connectionError,
        action: TiniStrings.retry,
        onAction: () {
          _state.setForced(UiState.normal);
          _init();
        },
      );
    }
    if (forced == UiState.queueFetching) {
      return _MessageCard(
        color: c.card,
        busy: true,
        text: TiniStrings.queueScanning,
        action: TiniStrings.backToNormal,
        onAction: () => _state.setForced(UiState.normal),
      );
    }
    if (item == null) {
      switch (_queue.status) {
        case QueueStatus.waking:
          return _MessageCard(
            color: c.card,
            busy: true,
            text: TiniStrings.serverWaking,
          );
        case QueueStatus.offline:
          return _MessageCard(
            color: c.card,
            icon: Icons.wifi_off_rounded,
            text: TiniStrings.offlineWillResume,
            action: TiniStrings.retry,
            onAction: _queue.retry,
          );
        case QueueStatus.failed:
          return _MessageCard(
            color: c.card,
            icon: Icons.cloud_off_rounded,
            text: _queue.message ?? TiniStrings.unreachable,
            action: TiniStrings.retry,
            onAction: _queue.retry,
          );
        case QueueStatus.exhausted:
          return _MessageCard(
            color: c.card,
            icon: Icons.library_music_rounded,
            text: _queue.stale > 0
                ? TiniStrings.staleTracks(_queue.stale)
                : TiniStrings.queuePreparing,
            action: _queue.stale > 0
                ? TiniStrings.refreshLibrary
                : TiniStrings.retry,
            onAction: _queue.stale > 0 ? _queue.refreshLibrary : _queue.retry,
            secondaryAction: _state.profileBuilt
                ? TiniStrings.goToDiscover
                : null,
            onSecondary: _openDiscover,
          );
        case QueueStatus.ready:
        case QueueStatus.filling:
          return _MessageCard(
            color: c.card,
            busy: true,
            text: TiniStrings.queueScanning,
          );
      }
    }
    return RatingSwipeCard(
      key: ValueKey(item.track),
      api: widget.api,
      item: item,
      behind: _queue.cards.skip(1).take(2).toList(),
      color: c.card,
      enabled: canVote,
      peek: _peekPending,
      onPeeked: () => _peekPending = false,
      onLater: _later,
      onSkip: () => _answer(null),
      leaving: _leaving,
      onLeft: _onLeft,
      onRelease: (dx) => _releaseDx = dx,
    );
  }
}

class _ProfileBand extends StatelessWidget {
  const _ProfileBand({
    required this.built,
    required this.busy,
    required this.onBuild,
  });
  final bool built;
  final bool busy;
  final VoidCallback onBuild;

  @override
  Widget build(BuildContext context) {
    final c = TiniCosmicColors.of(context);
    return Container(
      height: 52,
      padding: const EdgeInsets.only(left: 12, right: 6),
      decoration: BoxDecoration(
        color: c.card,
        borderRadius: BorderRadius.circular(TiniTokens.rMd),
        border: Border.all(color: c.primary.withValues(alpha: 0.4)),
      ),
      child: Row(
        children: [
          Icon(Icons.graphic_eq_rounded, size: 20, color: c.primary),
          const SizedBox(width: 8),
          Expanded(
            child: Text(
              'Tını profilin hazır',
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: Theme.of(context).textTheme.labelLarge,
            ),
          ),
          SizedBox(
            width: 168,
            child: StudioButton(
              dense: true,
              icon: built ? Icons.sync_rounded : Icons.auto_awesome_rounded,
              label: built ? 'Profili Güncelle' : 'Profili Kur',
              busy: busy,
              onPressed: busy ? null : onBuild,
            ),
          ),
        ],
      ),
    );
  }
}

BoxDecoration _cardDecoration(BuildContext context, Color color) {
  final t = TiniTokens.of(context);
  return BoxDecoration(
    borderRadius: BorderRadius.circular(TiniTokens.rHero),
    color: t.surface1,
    border: Border.all(color: t.line),
    boxShadow: [
      BoxShadow(
        color: t.scrim.withValues(alpha: 0.25),
        blurRadius: 24,
        offset: const Offset(0, 10),
      ),
    ],
  );
}

class _SkeletonCard extends StatelessWidget {
  const _SkeletonCard({required this.color});
  final Color color;

  @override
  Widget build(BuildContext context) {
    final bar = Theme.of(context).colorScheme.onSurface.withValues(alpha: 0.12);
    Widget block(double? w, double h, double r) => Container(
      width: w,
      height: h,
      decoration: BoxDecoration(
        color: bar,
        borderRadius: BorderRadius.circular(r),
      ),
    );
    return Container(
      decoration: _cardDecoration(context, color),
      padding: const EdgeInsets.all(14),
      child: Breathing(
        period: const Duration(milliseconds: 900),
        child: Column(
          children: [
            Flexible(
              child: Center(
                child: AspectRatio(
                  aspectRatio: 1,
                  child: Container(
                    decoration: BoxDecoration(
                      color: bar,
                      borderRadius: BorderRadius.circular(TiniTokens.rCard),
                    ),
                  ),
                ),
              ),
            ),
            const SizedBox(height: 14),
            block(180, 20, 6),
            const SizedBox(height: 8),
            block(110, 14, 6),
            const SizedBox(height: 8),
            Align(alignment: Alignment.centerRight, child: block(150, 40, 20)),
          ],
        ),
      ),
    );
  }
}

class _MessageCard extends StatelessWidget {
  const _MessageCard({
    required this.color,
    required this.text,
    this.icon,
    this.busy = false,
    this.action,
    this.onAction,
    this.secondaryAction,
    this.onSecondary,
  });
  final Color color;
  final String text;
  final IconData? icon;
  final bool busy;
  final String? action;
  final VoidCallback? onAction;
  final String? secondaryAction;
  final VoidCallback? onSecondary;

  @override
  Widget build(BuildContext context) {
    final c = TiniCosmicColors.of(context);
    return Container(
      width: double.infinity,
      decoration: _cardDecoration(context, color),
      padding: const EdgeInsets.all(24),
      child: Center(
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              if (busy)
                const SizedBox(
                  width: 40,
                  height: 40,
                  child: CircularProgressIndicator(),
                )
              else if (icon != null)
                Icon(icon, size: 48, color: c.primary),
              const SizedBox(height: 16),
              Text(text, textAlign: TextAlign.center),
              if (action != null) ...[
                const SizedBox(height: 16),
                FilledButton.tonal(onPressed: onAction, child: Text(action!)),
              ],
              if (secondaryAction != null) ...[
                const SizedBox(height: 8),
                TextButton(
                  onPressed: onSecondary,
                  child: Text(secondaryAction!),
                ),
              ],
            ],
          ),
        ),
      ),
    );
  }
}
