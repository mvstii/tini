import 'app_state.dart' show tourVotes;

/// Her seviyede bir sonrakine geçiş eşiği bu kadar artar (30, 40, 50, ...).
const levelStepVotes = 10;

/// [level] seviyesinden bir üste çıkmak için gereken oy sayısı.
/// Seviye 1 → 2 başlangıç turudur ([tourVotes]); sonrası her seviyede [levelStepVotes] artar.
int votesToAdvance(int level) => tourVotes + (level - 1) * levelStepVotes;

/// Toplam oydan türetilen seviye durumu.
class LevelProgress {
  const LevelProgress(this.level, this.inLevel, this.span);

  /// 1'den başlar.
  final int level;

  /// Bu seviyede verilmiş oy sayısı (0 ≤ inLevel < span).
  final int inLevel;

  /// Bu seviyeyi geçmek için gereken oy sayısı.
  final int span;

  double get fraction => span <= 0 ? 0 : inLevel / span;
}

LevelProgress levelProgressFor(int total) {
  var level = 1;
  var left = total < 0 ? 0 : total;
  while (left >= votesToAdvance(level)) {
    left -= votesToAdvance(level);
    level++;
  }
  return LevelProgress(level, left, votesToAdvance(level));
}
