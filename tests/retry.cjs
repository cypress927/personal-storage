const assert = require("node:assert/strict");

// Simulate two responses lost after commit. The next click in the same
// dialog must recover the receipt, without creating a second resource.
module.exports = async function retryDialog(page, action, dialog, submit, completed) {
  const attempts = [];
  const loseReply = async route => {
    const body = route.request().postDataJSON();
    if (body.action !== action) return route.continue();
    attempts.push(body);
    if (attempts.length > 2) return route.continue();
    const result = await route.fetch();
    assert(result.ok());
    await route.abort();
  };
  await page.route("**/api/action", loseReply);
  try {
    await submit.click();
    await dialog.getByText(/连接中断/).waitFor();
    await submit.click();
    await completed();
    assert.equal(attempts.length, 3);
    assert.deepEqual(attempts[1], attempts[0]);
    assert.deepEqual(attempts[2], attempts[0]);
  } finally {
    await page.unroute("**/api/action", loseReply);
  }
};
