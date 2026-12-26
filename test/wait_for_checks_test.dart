import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

/// Runs the wait with a stand-in for `gh` that gives one answer for each question.
Future<({int code, List<String> asked})> _wait(
  List<String> answers, {
  String ref = 'refs/heads/main',
}) async {
  final folder = await Directory.systemTemp.createTemp('wait_for_checks_');
  try {
    final asked = File('${folder.path}/asked');
    final queue = File('${folder.path}/answers');
    await queue.writeAsString('${answers.join('\n')}\n');
    final gh = File('${folder.path}/gh');
    await gh.writeAsString(
      [
        '#!/bin/bash',
        'set -eu',
        r'printf "%s\n" "$2" >> "$TEST_ASKED"',
        r'answer=$(sed -n "$(wc -l < "$TEST_ASKED")p" "$TEST_ANSWERS")',
        r'[ "$answer" != refused ] || exit 1',
        r'printf "%s\n" "$answer"',
        '',
      ].join('\n'),
    );
    await Process.run('chmod', ['+x', gh.path]);
    // Started as the workflow starts it, so a file that may not be started fails here too.
    final result = await Process.run(
      '.github/scripts/wait-for-checks.sh',
      const <String>[],
      environment: {
        'PATH': '${folder.path}:/usr/bin:/bin',
        'TEST_ASKED': asked.path,
        'TEST_ANSWERS': queue.path,
        'GITHUB_REPOSITORY': 'owner/project',
        'GITHUB_SHA': 'a' * 40,
        'GITHUB_REF': ref,
        'CHECKS_SECONDS_BETWEEN': '0',
        'CHECKS_TRIES': '3',
      },
    );
    return (
      code: result.exitCode,
      asked: asked.existsSync() ? asked.readAsLinesSync() : <String>[],
    );
  } finally {
    await folder.delete(recursive: true);
  }
}

void main() {
  final cases = <({List<String> answers, int code, int questions})>[
    (answers: ['completed success'], code: 0, questions: 1),
    (answers: ['no run yet', 'refused', 'completed success'], code: 0, questions: 3),
    (answers: ['in_progress null', 'completed failure'], code: 1, questions: 2),
    (answers: ['completed cancelled'], code: 1, questions: 1),
    (answers: ['completed skipped'], code: 1, questions: 1),
    (answers: ['no run yet', 'queued null', 'in_progress null'], code: 1, questions: 3),
    (answers: ['refused', 'refused', 'refused'], code: 1, questions: 3),
  ];
  for (final (:answers, :code, :questions) in cases) {
    test('the deploy ends with $code after: ${answers.join(', ')}', () async {
      final (code: ended, :asked) = await _wait(answers);
      expect(ended, code);
      expect(asked, hasLength(questions));
      final question = '?head_sha=${'a' * 40}&event=push&branch=main&per_page=1';
      expect(asked.toSet(), {'repos/owner/project/actions/workflows/ci.yml/runs$question'});
    });
  }

  test('another branch never deploys', () async {
    final (code: ended, :asked) = await _wait(['completed success'], ref: 'refs/heads/feature');
    expect(ended, 1);
    expect(asked, isEmpty);
  });
}
