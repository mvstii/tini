import 'package:flutter/material.dart';

import 'cosmic_colors.dart';

/// Oy skalası (1–6): renk ve gradyan tek yerden; her ekranda aynıdır.
abstract final class TiniVote {
  static const c1 = Color(0xFFFF4D5E);
  static const c2 = Color(0xFFFF8A4C);
  static const c3 = Color(0xFFFFC24B);
  static const c4 = Color(0xFFA3E05C);
  static const c5 = Color(0xFF3DD9B5);
  static const efsaneStart = Color(0xFF8A6BFF);
  static const efsaneEnd = Color(0xFFFF4FD8);

  /// 120°: sol üstten sağ alta.
  static const efsaneGradient = LinearGradient(
    begin: Alignment(-0.866, -0.5),
    end: Alignment(0.866, 0.5),
    colors: [efsaneStart, efsaneEnd],
  );

  /// 1–5 için düz renk; 6 (Efsane) gradyandır, düz renk olarak başlangıç tonu döner.
  static Color color(int vote) => switch (vote) {
        1 => c1,
        2 => c2,
        3 => c3,
        4 => c4,
        5 => c5,
        _ => efsaneStart,
      };

  /// Efsane için gradyan, diğerleri için null.
  static Gradient? gradient(int vote) => vote == 6 ? efsaneGradient : null;

  /// Oy anı hareket süreleri: kartın uçarak çıkışı, yeni kartın yükselmesi, oy rengi flaşı.
  static const exit = Duration(milliseconds: 240);
  static const rise = Duration(milliseconds: 220);
  static const flash = Duration(milliseconds: 120);
}

/// Tasarım tokenları: yüzey rolleri, oy/slot/servis renkleri, tipografi, yarıçap ve boşluk.
/// Ekran kodunda sabit renk, yazı boyu veya yarıçap yazılmaz; hepsi buradan gelir.
/// Yüzey rolleri gün batımı paletine eşlenir: koyuda mürdüm, açıkta şeftali.
@immutable
class TiniTokens extends ThemeExtension<TiniTokens> {
  const TiniTokens({
    required this.bg,
    required this.surface1,
    required this.surface2,
    required this.sheet,
    required this.line,
    required this.text,
    required this.muted,
    required this.muted2,
    required this.tabBar,
    required this.miniPlayer,
    required this.scrim,
  });

  // --- Yüzey rolleri ---
  final Color bg;
  final Color surface1;
  final Color surface2;
  final Color sheet;
  final Color line;
  final Color text;
  final Color muted;
  final Color muted2;

  /// %90 opaklık; arkasına 20 blur uygulanır.
  final Color tabBar;

  /// %96 opaklık; arkasına 20 blur uygulanır.
  final Color miniPlayer;
  final Color scrim;

  static final dark = TiniTokens(
    bg: TiniCosmicColors.dark.scaffold,
    surface1: TiniCosmicColors.dark.card,
    surface2: TiniCosmicColors.dark.raised,
    sheet: const Color(0xFF221322),
    line: const Color(0x14FFFFFF),
    text: const Color(0xFFFBF3F5),
    muted: TiniCosmicColors.dark.textSecondary,
    muted2: TiniCosmicColors.dark.textTertiary,
    tabBar: const Color(0xE6140A14),
    miniPlayer: const Color(0xF5261627),
    scrim: const Color(0x99000000),
  );

  static final light = TiniTokens(
    bg: TiniCosmicColors.light.scaffold,
    surface1: TiniCosmicColors.light.card,
    surface2: TiniCosmicColors.light.raised,
    sheet: const Color(0xFFFFFAF7),
    line: const Color(0x14000000),
    text: const Color(0xFF2A1420),
    muted: TiniCosmicColors.light.textSecondary,
    muted2: TiniCosmicColors.light.textTertiary,
    tabBar: const Color(0xE6FFF6F1),
    miniPlayer: const Color(0xF5FFFFFF),
    scrim: const Color(0x66000000),
  );

  // --- Marka ---
  /// Mercandan kehribara; Efsane gradyanından ayrıdır (açısı aynı). Logo, ilerleme
  /// çubukları ve önizleme düğmesinde kullanılır.
  static const brandGradient = LinearGradient(
    begin: Alignment(-0.866, -0.5),
    end: Alignment(0.866, 0.5),
    colors: [Color(0xFFFF6B6B), Color(0xFFFFB84D)],
  );
  static const activeTab = Color(0xFFE0603F);

  /// Marka gradyanı üstündeki metin ve simge.
  static const onBrand = Color(0xFF2A0F1E);

  /// Birincil düğme gradyanının açık temadaki koyu ucu (beyaz yazı okunur).
  static const buttonTailLight = Color(0xFF8A2F5A);

  // --- Slot renkleri ---
  static const slotFit = Color(0xFF3DD9B5);
  static const slotUnheard = Color(0xFFFFC24B);
  static const slotExplore = Color(0xFF8A6BFF);
  static const slotFresh = Color(0xFFFF4FD8);

  // --- Servis renkleri (logo yok; ad + simge rengiyle ayrışır) ---
  static const apple = Color(0xFFFA2D48);
  static const spotify = Color(0xFF1ED760);

  // --- Zevk modu simge renkleri ---
  static const modeMoon = Color(0xFF8A6BFF);
  static const modeSpiral = Color(0xFFFFC24B);
  static const modeRecord = Color(0xFF3DD9B5);
  static const modeBolt = Color(0xFFFF4FD8);
  static const modeWave = Color(0xFFFF8A4C);

  // --- Yüzey efektleri (ortak gölge, nebula, yıldız tozu) ---
  static const shadowDeep = Color(0x99000000);
  static const shadowDeeper = Color(0xCC000000);
  static const shadowTintLight = Color(0xFF8A3A3A);
  static const nebulaTopDark = Color(0xFF6B1F4F);
  static const nebulaBottomDark = Color(0xFF8A3A22);
  static const nebulaTopLight = Color(0xFFF5C0A8);
  static const nebulaBottomLight = Color(0xFFF7D9A0);
  static const starDark = Color(0xFFFFE6D6);
  static const starLight = Color(0xFFC9705A);
  static const lightCardTop = Color(0xFFFFFFFF);
  static const lightCardBottom = Color(0xFFFFFAF7);
  static const lightAccent = Color(0xFFA8433A);
  static const onLightFill = Color(0xFF2A1420);
  static const pink = Color(0xFFE0479E);

  // Günün şarkısı kartı (keşfet kahramanı)
  static const heroFillDark = [Color(0xFF4A1F3A), Color(0xFF2E1228)];
  static const heroFillLight = [Color(0xFFFFEDE4), Color(0xFFFBDCCD)];
  static const heroEdgeDarkHi = Color(0xFFE8C98A);
  static const heroEdgeDarkLo = Color(0xFFE8A48C);
  static const heroEdgeLightHi = Color(0xFFB08A3E);
  static const heroEdgeLightLo = Color(0xFFC8735A);

  // Spotify bağlantı vurgusu: koyuda marka yeşili, açıkta okunur koyu ton
  static const spotifyOnLight = Color(0xFF138A3D);

  // Gerekçe şeridi yüksekliği (dekoratif segmentli çubuk)
  static const double reasonStripHeight = 4;

  // --- Yarıçaplar ---
  static const double rXs = 6;
  static const double rCoverSmall = 8;
  static const double rMd = 12;
  static const double rChip = 14;
  static const double rCard = 16;
  static const double rLg = 20;
  static const double rXl = 24;
  static const double rHero = 22;
  static const double rVote = 26;
  static const double rSheet = 28;
  static const double rPill = 999;

  // --- Boşluk ---
  static const double pageMargin = 16;
  static const double listMargin = 16;
  static const double sectionGap = 20;

  // --- Bulanıklık ---
  static const double blur = 20;

  // --- Tipografi: Inter; başlıklar Inter Display (opsz ekseni 32), -%2,5 harf aralığı ---
  static TextStyle _inter(double size, double weight,
      {bool display = false, double spacing = 0, double? height}) {
    return TextStyle(
      fontFamily: 'Inter',
      fontSize: size,
      fontWeight: FontWeight.values[((weight / 100).round() - 1).clamp(0, 8)],
      fontVariations: [FontVariation('wght', weight), FontVariation('opsz', display ? 32 : 14)],
      letterSpacing: spacing * size,
      height: height,
    );
  }

  static final largeTitle = _inter(34, 800, display: true, spacing: -0.025, height: 1.1);
  static final heroTitle = _inter(34, 900, display: true, spacing: -0.025, height: 1.05);
  static final screenTitle = _inter(26, 800, display: true, spacing: -0.025, height: 1.12);
  static final section = _inter(18, 800, display: true, spacing: -0.025, height: 1.2);
  static final cardTitle = _inter(16, 800, display: true, spacing: -0.025, height: 1.2);
  static final body = _inter(13.5, 400, height: 1.4);
  static final bodyLarge = body.copyWith(fontSize: 16);
  static final bodyLead = body.copyWith(fontSize: 15);
  static final bodyStrong = _inter(13.5, 600, height: 1.4);
  static final secondary = _inter(12, 500, height: 1.35);
  static final caption = _inter(11, 500, height: 1.3);

  /// Büyük harfe çevirmeyi çağıran yapar (`toUpperCase`).
  static final kicker = _inter(10.5, 700, spacing: 0.12);
  static final tabLabel = _inter(10.5, 600);

  /// Küçük rozet yazısı (ör. "YENİ"): 9 pt, kalın, geniş aralık.
  static final badge = _inter(9, 800, spacing: 0.11);

  /// Başlık üstü etiketi, 11 pt.
  static final kickerLarge = _inter(11, 700, spacing: 0.127);

  /// Avatar baş harfi: boyuta orantılı.
  static TextStyle initial(double box) => _inter(box * 0.42, 700);

  /// Logo harfi: boyuta orantılı.
  static TextStyle logoLetter(double box) => _inter(box * 0.52, 800, display: true, height: 1);

  /// Temaya kayıtlı tokenları verir; kayıtlı değilse parlaklığa göre seçer.
  static TiniTokens of(BuildContext context) {
    final theme = Theme.of(context);
    return theme.extension<TiniTokens>() ??
        (theme.brightness == Brightness.dark ? dark : light);
  }

  @override
  TiniTokens copyWith({Color? bg, Color? surface1, Color? surface2}) => TiniTokens(
        bg: bg ?? this.bg,
        surface1: surface1 ?? this.surface1,
        surface2: surface2 ?? this.surface2,
        sheet: sheet,
        line: line,
        text: text,
        muted: muted,
        muted2: muted2,
        tabBar: tabBar,
        miniPlayer: miniPlayer,
        scrim: scrim,
      );

  @override
  TiniTokens lerp(ThemeExtension<TiniTokens>? other, double t) {
    if (other is! TiniTokens) return this;
    return TiniTokens(
      bg: Color.lerp(bg, other.bg, t)!,
      surface1: Color.lerp(surface1, other.surface1, t)!,
      surface2: Color.lerp(surface2, other.surface2, t)!,
      sheet: Color.lerp(sheet, other.sheet, t)!,
      line: Color.lerp(line, other.line, t)!,
      text: Color.lerp(text, other.text, t)!,
      muted: Color.lerp(muted, other.muted, t)!,
      muted2: Color.lerp(muted2, other.muted2, t)!,
      tabBar: Color.lerp(tabBar, other.tabBar, t)!,
      miniPlayer: Color.lerp(miniPlayer, other.miniPlayer, t)!,
      scrim: Color.lerp(scrim, other.scrim, t)!,
    );
  }
}
