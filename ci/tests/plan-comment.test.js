// node --test ci/tests/plan-comment.test.js
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('fs');
const os = require('os');
const path = require('path');
const run = require('../scripts/plan-comment.js');

function fakeGithub(existing) {
  const calls = [];
  return {
    calls,
    paginate: async () => existing,
    rest: {
      issues: {
        listComments: () => {},
        createComment: async (args) => calls.push(['create', args]),
        updateComment: async (args) => calls.push(['update', args]),
      },
    },
  };
}
const context = { serverUrl: 'https://github.com', repo: { owner: 'o', repo: 'r' }, runId: 7, issue: { number: 3 } };
const core = { info: () => {} };

function planFile(text) {
  const file = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'plan-')), 'plan.txt');
  fs.writeFileSync(file, text);
  return file;
}

test('body has marker, summary line and is truncated', () => {
  const body = run.body('dev', 'x\nPlan: 1 to add, 0 to change, 0 to destroy.\n', 'u');
  assert.ok(body.startsWith('<!-- terraform-plan:dev -->'));
  assert.ok(body.includes('Plan: 1 to add'));
  const long = run.body('dev', 'y'.repeat(70000), 'u');
  assert.ok(long.length < 65536 && long.includes('Truncated'));
});

test('creates a comment when none exists', async () => {
  const github = fakeGithub([{ id: 1, body: 'unrelated' }]);
  await run({ github, context, core, environment: 'dev', planFile: planFile('No changes. ok') });
  assert.equal(github.calls[0][0], 'create');
  assert.equal(github.calls[0][1].issue_number, 3);
});

test('updates the comment of the same environment', async () => {
  const github = fakeGithub([{ id: 9, body: '<!-- terraform-plan:dev -->\nold' }, { id: 8, body: '<!-- terraform-plan:prod -->' }]);
  await run({ github, context, core, environment: 'dev', planFile: planFile('No changes.') });
  assert.deepEqual(github.calls.map((c) => [c[0], c[1].comment_id]), [['update', 9]]);
});
