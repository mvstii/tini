import 'dart:async';

import 'package:flutter/material.dart';

import '../api.dart';
import '../strings.dart';
import '../theme/cosmic_colors.dart';
import '../theme/tini_tokens.dart';
import '../widgets/like_button.dart';
import '../widgets/preview_button.dart';
import '../widgets/studio.dart';
import 'rating_screen.dart' show openInSpotify;

String _msg(Object e) => e is ApiException ? e.message : 'Bağlantı hatası, tekrar dene';

class _Thumb extends StatelessWidget {
  const _Thumb(this.url);
  final String? url;

  @override
  Widget build(BuildContext context) {
    final c = TiniCosmicColors.of(context);
    final fallback = Container(
        width: 48, height: 48, color: c.card, child: const Icon(Icons.music_note_rounded));
    return ClipRRect(
      borderRadius: BorderRadius.circular(TiniTokens.rCoverSmall),
      child: url == null
          ? fallback
          : Image.network(url!,
              width: 48, height: 48, fit: BoxFit.cover, errorBuilder: (_, _, _) => fallback),
    );
  }
}

String _title(TrackCard t) => t.title ?? 'Şarkı bilgisi yükleniyor…';

/// Servis aramasından şarkı bulur; sonuca dokununca yorum sayfası açılır.
class SearchScreen extends StatefulWidget {
  const SearchScreen({super.key, required this.api});
  final Api api;

  @override
  State<SearchScreen> createState() => _SearchScreenState();
}

class _SearchScreenState extends State<SearchScreen> {
  final _ctl = TextEditingController();
  Timer? _debounce;
  List<TrackCard>? _results;
  bool _busy = false;
  String? _error;
  int _gen = 0; // geç gelen eski yanıt yenisini ezmesin

  @override
  void dispose() {
    _debounce?.cancel();
    _ctl.dispose();
    super.dispose();
  }

  void _changed(String v) {
    _debounce?.cancel();
    if (v.trim().length < 2) {
      setState(() {
        _results = null;
        _error = null;
      });
      return;
    }
    _debounce = Timer(const Duration(milliseconds: 500), _run);
  }

  Future<void> _run() async {
    final q = _ctl.text.trim();
    if (q.length < 2) return;
    final gen = ++_gen;
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      final r = await widget.api.searchTracks(q);
      if (mounted && gen == _gen) setState(() => _results = r);
    } catch (e) {
      if (mounted && gen == _gen) setState(() => _error = _msg(e));
    } finally {
      if (mounted && gen == _gen) setState(() => _busy = false);
    }
  }

  Future<void> _later(TrackCard t) async {
    final m = ScaffoldMessenger.of(context);
    try {
      await widget.api.addLater(t.track);
      Haptics.success();
      m.showSnackBar(const SnackBar(content: Text(TiniStrings.laterAdded)));
    } catch (e) {
      Haptics.warn();
      m.showSnackBar(SnackBar(content: Text(_msg(e))));
    }
  }

  @override
  Widget build(BuildContext context) {
    final r = _results;
    return Scaffold(
      appBar: AppBar(
        title: TextField(
          key: const ValueKey('search-field'),
          controller: _ctl,
          autofocus: true,
          textInputAction: TextInputAction.search,
          decoration: const InputDecoration(hintText: 'Şarkı ya da sanatçı ara', border: InputBorder.none),
          onChanged: _changed,
          onSubmitted: (_) {
            _debounce?.cancel();
            _run();
          },
        ),
        bottom: _busy ? const PreferredSize(
            preferredSize: Size.fromHeight(2), child: LinearProgressIndicator(minHeight: 2)) : null,
      ),
      body: _error != null
          ? Center(child: Padding(padding: const EdgeInsets.all(16), child: StateNote.error(_error!, onRetry: _run)))
          : r == null
              ? const Center(child: Text('Dinlediğin ya da merak ettiğin şarkıyı ara'))
              : r.isEmpty
                  ? const Center(child: Padding(padding: EdgeInsets.all(16), child: StateNote.empty('Sonuç yok', icon: Icons.search_off_rounded)))
                  : ListView.builder(
                      itemCount: r.length,
                      itemBuilder: (_, i) {
                        final t = r[i];
                        return ListTile(
                          leading: _Thumb(t.image),
                          title: Text(_title(t), maxLines: 1, overflow: TextOverflow.ellipsis),
                          subtitle:
                              Text(t.artistLine, maxLines: 1, overflow: TextOverflow.ellipsis),
                          trailing: IconButton(
                            icon: const Icon(Icons.bookmark_add_outlined),
                            tooltip: 'Sonra dinle',
                            onPressed: () => _later(t),
                          ),
                          onTap: () => Navigator.of(context).push(MaterialPageRoute<void>(
                              builder: (_) => TrackScreen(api: widget.api, card: t))),
                        );
                      },
                    ),
    );
  }
}

/// "Sonra dinle" ve "Beğendiklerim" listeleri: önizleme, beğeni, tek şarkıyı oylama, yorum
/// sayfası, Spotify'da aç. Sonra dinle'de oy verilen şarkı listeden çıkar.
class LaterScreen extends StatefulWidget {
  const LaterScreen({super.key, required this.api, this.likes = false});
  final Api api;

  /// true: "Beğendiklerim" (beğeni geri çekilince satır kalkar); false: "Sonra dinle".
  final bool likes;

  @override
  State<LaterScreen> createState() => _LaterScreenState();
}

class _LaterScreenState extends State<LaterScreen> {
  List<TrackCard>? _items;
  String? _error;
  bool _exporting = false;

  bool get _likes => widget.likes;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Timer? _retry;
  int _retries = 0;

  @override
  void dispose() {
    _retry?.cancel();
    super.dispose();
  }

  void _reload() {
    setState(() => _error = null);
    _load();
  }

  Future<void> _load() async {
    try {
      final r = _likes ? await widget.api.likesList() : await widget.api.laterList();
      if (!mounted) return;
      setState(() => _items = r);
      // Sunucu eksik başlıkları istek başına sınırlı sayıda yeniler; kalan varsa kısa aralıkla
      // yeniden dene (her turda biraz daha dolar).
      _retry?.cancel();
      if (r.any((t) => t.title == null) && _retries < 6) {
        _retries++;
        _retry = Timer(const Duration(seconds: 2), _load);
      }
    } catch (e) {
      if (mounted && _items == null) setState(() => _error = _msg(e));
    }
  }

  void _drop(TrackCard t) =>
      setState(() => _items = _items!.where((e) => e.track != t.track).toList());

  Future<void> _remove(TrackCard t) async {
    final m = ScaffoldMessenger.of(context);
    try {
      await (_likes ? widget.api.removeLike(t.track) : widget.api.removeLater(t.track));
      if (!mounted) return;
      _drop(t);
      Haptics.success();
      m
        ..clearSnackBars()
        ..showSnackBar(SnackBar(
          content: Text(_likes ? 'Beğenilerden çıkarıldı' : 'Listeden çıkarıldı'),
          action: SnackBarAction(label: TiniStrings.undo, onPressed: () => _restore(t)),
        ));
    } catch (e) {
      m.showSnackBar(SnackBar(content: Text(_msg(e))));
    }
  }

  Future<void> _restore(TrackCard t) async {
    final m = ScaffoldMessenger.of(context);
    try {
      await (_likes ? widget.api.addLike(t.track) : widget.api.addLater(t.track));
      await _load();
    } catch (e) {
      m.showSnackBar(SnackBar(content: Text(_msg(e))));
    }
  }

  /// Yalnızca bu şarkıyı oylar (yeni bir oy olayı). Sonra dinle'den oylanan şarkı listeden çıkar.
  Future<void> _vote(TrackCard t) async {
    final c = TiniCosmicColors.of(context);
    final picked = await showModalBottomSheet<int>(
      context: context,
      isScrollControlled: true,
      builder: (ctx) => SafeArea(
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              ListTile(
                  title: Text(_title(t), maxLines: 1, overflow: TextOverflow.ellipsis),
                  subtitle: Text(t.artistLine, maxLines: 1, overflow: TextOverflow.ellipsis)),
              for (var v = 1; v <= 6; v++)
                ListTile(
                  key: ValueKey('vote-$v'),
                  leading: Icon(c.votes[v]!.icon, color: c.votes[v]!.fg),
                  title: Text('$v · ${c.votes[v]!.label}'),
                  onTap: () => Navigator.pop(ctx, v),
                ),
            ],
          ),
        ),
      ),
    );
    if (picked == null || !mounted) return;
    final m = ScaffoldMessenger.of(context);
    try {
      await widget.api.castVote(t.track, picked);
      if (!_likes) {
        try {
          await widget.api.removeLater(t.track);
        } catch (_) {} // oy yazıldı; listeden çıkarma başarısızsa şarkı listede kalır
        if (mounted) _drop(t);
      }
      Haptics.success();
      m.showSnackBar(SnackBar(content: Text('Oylandı: ${c.votes[picked]!.label}')));
    } catch (e) {
      m.showSnackBar(SnackBar(content: Text(_msg(e))));
    }
  }

  Future<void> _export() async {
    final m = ScaffoldMessenger.of(context);
    setState(() => _exporting = true);
    try {
      final r = await widget.api.exportLater();
      if (r.added > 0) Haptics.success();
      m.clearSnackBars();
      m.showSnackBar(SnackBar(
          content: Text(r.added == 0
              ? 'Spotify’da bulunan şarkı yok'
              : '${r.added} şarkı Spotify çalma listesine yazıldı'
                  '${r.skipped > 0 ? ' (${r.skipped} atlandı)' : ''}')));
    } catch (e) {
      m.showSnackBar(SnackBar(content: Text(_msg(e))));
    } finally {
      if (mounted) setState(() => _exporting = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final items = _items;
    return Scaffold(
      appBar: AppBar(
        title: Text(_likes ? 'Beğendiklerim' : 'Sonra dinle'),
        actions: [
          if (!_likes)
            TextButton.icon(
              onPressed: _exporting || items == null || items.isEmpty ? null : _export,
              icon: const Icon(Icons.playlist_add_rounded),
              label: const Text('Spotify’a aktar'),
            ),
        ],
      ),
      body: _error != null
          ? Center(child: Padding(padding: const EdgeInsets.all(16), child: StateNote.error(_error!, onRetry: _reload)))
          : items == null
              ? const SingleChildScrollView(padding: EdgeInsets.all(16), child: SkeletonList())
              : items.isEmpty
                  ? Center(child: Padding(padding: const EdgeInsets.all(16), child: StateNote.empty(
                      _likes
                          ? 'Henüz beğendiğin şarkı yok. Oylama kartındaki kalbe dokun.'
                          : 'Liste boş. Oylama ekranında bir kartı sağa kaydırınca '
                              'buraya eklenir.',
                      icon: _likes ? Icons.favorite_border_rounded : Icons.bookmark_border_rounded)))
                  : ListView.builder(
                      itemCount: items.length,
                      itemBuilder: (_, i) {
                        final t = items[i];
                        return ListTile(
                          key: ValueKey('row-${t.track}'),
                          leading: _Thumb(t.image),
                          title: Text(_title(t), maxLines: 1, overflow: TextOverflow.ellipsis),
                          subtitle:
                              Text(t.artistLine, maxLines: 1, overflow: TextOverflow.ellipsis),
                          trailing: Row(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              PreviewButton(
                                  api: widget.api,
                                  previewKey: '${_likes ? 'likes' : 'later'}-${t.track}',
                                  trackId: t.track),
                              LikeButton(
                                api: widget.api,
                                track: t.track,
                                liked: t.liked,
                                onChanged: (v) {
                                  t.liked = v;
                                  if (_likes && !v) _drop(t);
                                },
                              ),
                              PopupMenuButton<String>(
                                onSelected: (v) {
                                  switch (v) {
                                    case 'open':
                                      openInSpotify(_title(t), t.artistLine);
                                    case 'comments':
                                      Navigator.of(context).push(MaterialPageRoute<void>(
                                          builder: (_) =>
                                              TrackScreen(api: widget.api, card: t)));
                                    default:
                                      _remove(t);
                                  }
                                },
                                itemBuilder: (_) => [
                                  const PopupMenuItem(
                                      value: 'open', child: Text('Spotify’da aç')),
                                  const PopupMenuItem(value: 'comments', child: Text('Yorumlar')),
                                  if (!_likes)
                                    const PopupMenuItem(
                                        value: 'remove', child: Text('Listeden çıkar')),
                                ],
                              ),
                            ],
                          ),
                          onTap: () => _vote(t),
                        );
                      },
                    ),
    );
  }
}

/// Parça sayfası: kısa künye + herkese açık yorumlar (test kullanıcıları arasında).
class TrackScreen extends StatefulWidget {
  const TrackScreen({super.key, required this.api, required this.card});
  final Api api;
  final TrackCard card;

  @override
  State<TrackScreen> createState() => _TrackScreenState();
}

class _TrackScreenState extends State<TrackScreen> {
  final _ctl = TextEditingController();
  late TrackCard _card = widget.card;
  List<TrackComment>? _items;
  String? _error;
  bool _sending = false;

  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void dispose() {
    _ctl.dispose();
    super.dispose();
  }

  void _reload() {
    setState(() => _error = null);
    _load();
  }

  Future<void> _load() async {
    try {
      final r = await widget.api.comments(_card.track);
      if (mounted) {
        setState(() {
          _items = r.items;
          if (r.track.title != null) _card = r.track;
          _error = null;
        });
      }
    } catch (e) {
      if (!mounted) return;
      if (_items != null) {
        // Liste ekranda: yorumlar kalsın, hata yalnızca bildirilsin.
        ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(_msg(e))));
      } else {
        setState(() => _error = _msg(e));
      }
    }
  }

  Future<void> _send() async {
    final text = _ctl.text.trim();
    if (text.isEmpty || _sending) return;
    setState(() => _sending = true);
    final m = ScaffoldMessenger.of(context);
    try {
      await widget.api.addComment(_card.track, text);
      Haptics.success();
      _ctl.clear();
      await _load();
    } catch (e) {
      m.showSnackBar(SnackBar(content: Text(_msg(e))));
    } finally {
      if (mounted) setState(() => _sending = false);
    }
  }

  Future<void> _edit(TrackComment c) async {
    final ctl = TextEditingController(text: c.body);
    final text = await showDialog<String>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Yorumu düzenle'),
        content: TextField(controller: ctl, maxLines: 4, maxLength: 1000, autofocus: true),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx), child: const Text('Vazgeç')),
          FilledButton(
              onPressed: () => Navigator.pop(ctx, ctl.text.trim()), child: const Text('Kaydet')),
        ],
      ),
    );
    ctl.dispose();
    if (text == null || text.isEmpty || text == c.body) return;
    try {
      await widget.api.editComment(c.id, text);
      await _load();
    } catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(_msg(e))));
    }
  }

  Future<void> _delete(TrackComment c) async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Yorum silinsin mi?'),
        content: const Text('Bu işlem geri alınamaz.'),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Vazgeç')),
          FilledButton(onPressed: () => Navigator.pop(ctx, true), child: const Text('Sil')),
        ],
      ),
    );
    if (ok != true) return;
    try {
      await widget.api.deleteComment(c.id);
      await _load();
    } catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(_msg(e))));
    }
  }

  @override
  Widget build(BuildContext context) {
    final items = _items;
    return Scaffold(
      appBar: AppBar(title: const Text('Şarkı')),
      body: Column(
        children: [
          ListTile(
            leading: _Thumb(_card.image),
            title: Text(_title(_card), maxLines: 2, overflow: TextOverflow.ellipsis),
            subtitle: Text(_card.artistLine, maxLines: 1, overflow: TextOverflow.ellipsis),
            trailing: TextButton.icon(
              key: const ValueKey('track-open-spotify'),
              onPressed: () => openInSpotify(_title(_card), _card.artistLine),
              icon: const Icon(Icons.open_in_new_rounded, size: 18),
              label: const Text('Spotify’da aç'),
            ),
          ),
          const Divider(height: 1),
          Expanded(
            child: _error != null
                ? Center(child: Padding(padding: const EdgeInsets.all(16), child: StateNote.error(_error!, onRetry: _reload)))
                : items == null
                    ? const SingleChildScrollView(padding: EdgeInsets.all(16), child: SkeletonList())
                    : items.isEmpty
                        ? const Center(child: Padding(padding: EdgeInsets.all(16), child: StateNote.empty('Henüz yorum yok. İlk yorumu sen yaz.',
                            icon: Icons.chat_bubble_outline_rounded)))
                        : ListView.separated(
                            itemCount: items.length,
                            separatorBuilder: (_, _) => const Divider(height: 1),
                            itemBuilder: (_, i) {
                              final c = items[i];
                              final d = c.createdAt.toLocal();
                              return ListTile(
                                title: Text(c.body),
                                subtitle: Text(
                                    '${c.mine ? 'Sen' : c.author} · '
                                    '${d.day.toString().padLeft(2, '0')}.'
                                    '${d.month.toString().padLeft(2, '0')}.${d.year}'
                                    '${c.edited ? ' · düzenlendi' : ''}'),
                                trailing: c.mine
                                    ? PopupMenuButton<String>(
                                        onSelected: (v) => v == 'edit' ? _edit(c) : _delete(c),
                                        itemBuilder: (_) => const [
                                          PopupMenuItem(value: 'edit', child: Text('Düzenle')),
                                          PopupMenuItem(value: 'delete', child: Text('Sil')),
                                        ],
                                      )
                                    : null,
                              );
                            },
                          ),
          ),
          SafeArea(
            top: false,
            child: Padding(
              padding: const EdgeInsets.fromLTRB(12, 6, 4, 8),
              child: Row(
                children: [
                  Expanded(
                    child: TextField(
                      key: const ValueKey('comment-field'),
                      controller: _ctl,
                      minLines: 1,
                      maxLines: 4,
                      maxLength: 1000,
                      decoration: const InputDecoration(
                          hintText: 'Bu şarkı hakkında ne düşünüyorsun?', counterText: ''),
                    ),
                  ),
                  IconButton(
                    key: const ValueKey('comment-send'),
                    onPressed: _sending ? null : _send,
                    icon: const Icon(Icons.send_rounded),
                    tooltip: 'Gönder',
                  ),
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }
}
