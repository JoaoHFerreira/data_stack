// Create or update ONE pull-request comment per environment with the terraform plan.
// Called from actions/github-script in .github/workflows/_terraform.yml; tested by
// ci/tests/plan-comment.test.js (node --test).
'use strict';
const fs = require('fs');

const MAX = 60000; // GitHub comments are limited to 65536 characters

function body(environment, plan, runUrl) {
  const marker = `<!-- terraform-plan:${environment} -->`;
  let text = plan.trim();
  let note = '';
  if (text.length > MAX) {
    text = text.slice(text.length - MAX);
    note = `\n_Truncated: the full plan is in the [job summary](${runUrl})._\n`;
  }
  const summary = (plan.match(/^(Plan: .*|No changes\..*)$/m) || ['plan'])[0];
  return `${marker}\n### terraform plan: aws-${environment}\n\n${summary}\n\n` +
    `<details><summary>Show plan</summary>\n\n\`\`\`\n${text}\n\`\`\`\n</details>\n${note}\n` +
    `[workflow run](${runUrl})`;
}

async function run({ github, context, core, environment, planFile }) {
  const plan = fs.readFileSync(planFile, 'utf8');
  const runUrl = `${context.serverUrl}/${context.repo.owner}/${context.repo.repo}/actions/runs/${context.runId}`;
  const text = body(environment, plan, runUrl);
  const marker = text.split('\n')[0];
  const issue = { owner: context.repo.owner, repo: context.repo.repo, issue_number: context.issue.number };
  const comments = await github.paginate(github.rest.issues.listComments, issue);
  const existing = comments.find((c) => c.body && c.body.startsWith(marker));
  if (existing) {
    await github.rest.issues.updateComment({ owner: issue.owner, repo: issue.repo, comment_id: existing.id, body: text });
    core.info(`updated comment ${existing.id}`);
  } else {
    await github.rest.issues.createComment({ ...issue, body: text });
    core.info('created plan comment');
  }
}

module.exports = run;
module.exports.body = body;
