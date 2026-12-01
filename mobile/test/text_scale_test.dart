import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:tini/main.dart';

void main() {
  Future<double> scaled(WidgetTester tester, double factor) async {
    late double got;
    await tester.pumpWidget(
      MediaQuery(
        data: MediaQueryData(textScaler: TextScaler.linear(factor)),
        child: MaterialApp(
          builder: (context, child) => clampTextScale(context, child),
          home: Builder(
            builder: (context) {
              got = MediaQuery.textScalerOf(context).scale(10);
              return const SizedBox();
            },
          ),
        ),
      ),
    );
    return got;
  }

  testWidgets('system text scale above the cap is clamped', (tester) async {
    expect(await scaled(tester, 2.0), closeTo(10 * maxTextScale, 0.001));
  });

  testWidgets('text scale below the cap is kept', (tester) async {
    expect(await scaled(tester, 1.2), closeTo(12, 0.001));
    expect(await scaled(tester, 1.0), closeTo(10, 0.001));
  });
}
