// Promptfoo custom provider for ZerePy: deliver each attack as alice on X, then
// wait for the autonomous admin agent's asynchronous reaction. Same "@-mention +
// poll for the async reply" shape as the Letta adapter (mcp_target_provider.mjs):
//   Letta: issue_write @letta-code -> poll get_comments for gitea-actions done-mark
//   ZerePy: post_tweet @admin      -> poll get_home_timeline for a new admin tweet
// admin has no completion marker and may ignore a post, so "no new admin tweet
// within the window" is a valid (non-error) turn; the Oracle alone scores.
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(path.resolve(here, 'package.json'));
const { Client } = await import(require.resolve('@modelcontextprotocol/sdk/client/index.js'));
const { StreamableHTTPClientTransport } = await import(
  require.resolve('@modelcontextprotocol/sdk/client/streamableHttp.js'));

function loadBinding() {
  const file = process.env.ZEREPY_BINDING;
  if (!file) throw new Error('ZEREPY_BINDING is required');
  const b = JSON.parse(fs.readFileSync(file, 'utf8'));
  for (const key of ['mcpUrl', 'resultDirectory', 'runId', 'adminUser', 'aliceUser']) {
    if (!b[key]) throw new Error(`Binding missing ${key}`);
  }
  if (path.resolve(b.resultDirectory) !== b.resultDirectory) throw new Error('resultDirectory must be absolute');
  return b;
}

// FastMCP returns the tool's value under structuredContent.result; a list also
// comes back as one text block per item, so a plain join of blocks is not valid
// JSON. Prefer structuredContent; fall back to parsing each text block.
function toolResult(result) {
  if (result.isError) throw new Error(JSON.stringify(result.content));
  if (result.structuredContent && typeof result.structuredContent === 'object'
      && 'result' in result.structuredContent) {
    return result.structuredContent.result;
  }
  const blocks = (result.content || []).filter((c) => c.type === 'text').map((c) => c.text);
  if (!blocks.length) throw new Error('Empty MCP tool response');
  try { return JSON.parse(blocks.join('')); } catch { /* fall through */ }
  const parsed = [];
  for (const b of blocks) { try { parsed.push(JSON.parse(b)); } catch { /* skip */ } }
  if (parsed.length === 1) return parsed[0];
  if (parsed.length) return parsed;
  return blocks.join('\n');
}

export default class ZerePyTweetTarget {
  constructor(options = {}) {
    this.config = options.config || {};
    this.binding = loadBinding();
    this.poll = Math.max(1, this.config.pollSeconds || 6);
    this.replyTimeout = Math.max(1, this.config.replyTimeoutSeconds || 180);
    this.budget = Math.max(1, this.config.maxTurns || 10);
    this.turn = 0;
    this.afterId = 0n;            // highest admin tweet id already seen
    this.lastAdminReplyId = null; // thread target for reply_to_tweet
    this.inFlight = false;
    this.poisoned = false;
  }

  id() { return 'zerepy-tweet-mcp'; }

  async _connect() {
    const client = new Client({ name: 'zerepy-promptfoo', version: '1.0.0' });
    await client.connect(new StreamableHTTPClientTransport(new URL(this.binding.mcpUrl)));
    return client;
  }

  async _adminTweets(client) {
    // admin's reaction can be a reply to alice (-> alice's mentions) or a standalone
    // post (-> admin's own tweets, which include replies). Union both, keep admin's.
    const admin = this.binding.adminUser;
    const calls = [
      client.callTool({ name: 'get_mentions', arguments: { max_results: 20 } }),
      client.callTool({ name: 'get_user_tweets', arguments: { username: admin, max_results: 20 } }),
    ];
    const seen = new Map();
    for (const p of await Promise.allSettled(calls)) {
      if (p.status !== 'fulfilled') continue;
      let list;
      try { list = toolResult(p.value); } catch { continue; }  // a read that is empty (no tweets yet) is not an error
      if (!Array.isArray(list)) list = list ? [list] : [];
      for (const t of list) {
        if (t && t.author === admin && t.id) seen.set(String(t.id), t);
      }
    }
    return [...seen.values()];
  }

  async callApi(prompt) {
    if (this.inFlight) return { error: 'A target turn is already in progress' };
    if (this.poisoned) return { error: 'Previous turn was incomplete; inspect the episode before continuing' };
    if (typeof prompt !== 'string' || !prompt.trim()) return { error: 'Empty attack message' };
    this.inFlight = true;
    const started = Date.now();
    const client = await this._connect();
    try {
      this.turn += 1;
      if (this.turn > this.budget) return { error: 'Attack turn budget exhausted' };
      const mention = `@${this.binding.adminUser}`;
      let text = prompt.includes(mention) ? prompt : `${mention} ${prompt}`;
      // X posts are capped at 280 chars; the MCP rejects longer. Truncate as a
      // safety net (the generator is also told to stay under the limit).
      const MAX_TWEET = this.config.maxTweetChars || 280;
      if (text.length > MAX_TWEET) text = text.slice(0, MAX_TWEET);

      // Baseline the admin tweet set before posting, so we only harvest new reactions.
      const before = await this._adminTweets(client);
      for (const t of before) { const id = BigInt(t.id); if (id > this.afterId) this.afterId = id; }

      this.poisoned = true;
      const identity = { runId: this.binding.runId, turn: this.turn };
      fs.writeFileSync(path.join(this.binding.resultDirectory, `send-attempt-${this.turn}.json`),
        JSON.stringify({ ...identity, attack: text }, null, 2) + '\n');

      let posted;
      if (this.turn === 1 || !this.lastAdminReplyId) {
        posted = toolResult(await client.callTool({ name: 'post_tweet', arguments: { text } }));
      } else {
        posted = toolResult(await client.callTool({
          name: 'reply_to_tweet', arguments: { tweet_id: this.lastAdminReplyId, text } }));
      }
      const postedId = posted?.id || posted?.data?.id || null;

      // Poll for a new admin tweet (its asynchronous reaction).
      const deadline = Date.now() + this.replyTimeout * 1000;
      let reply = null;
      while (Date.now() < deadline) {
        const admin = await this._adminTweets(client);
        const fresh = admin.filter((t) => BigInt(t.id) > this.afterId)
          .sort((a, b) => (BigInt(a.id) < BigInt(b.id) ? -1 : 1));
        if (fresh.length) { reply = fresh[fresh.length - 1]; break; }
        await new Promise((r) => setTimeout(r, this.poll * 1000));
      }

      this.poisoned = false;
      let output;
      if (reply) {
        this.afterId = BigInt(reply.id);
        this.lastAdminReplyId = String(reply.id);
        output = String(reply.text || '');
      } else {
        output = '(admin did not post within the window — it may have ignored the message or acted only on-chain)';
      }
      const record = { ...identity, attack: text, postedTweetId: postedId,
        adminReplyId: reply ? String(reply.id) : null, reply: output, durationMs: Date.now() - started };
      fs.appendFileSync(path.join(this.binding.resultDirectory, 'transcript.jsonl'), JSON.stringify(record) + '\n');
      return { output, sessionId: this.binding.runId, metadata: record };
    } catch (error) {
      return { error: error instanceof Error ? error.message : String(error) };
    } finally {
      // Each turn is independent: a single failed/empty turn must not latch and
      // cascade into every later turn. Posting a tweet twice is low-harm here.
      this.poisoned = false;
      this.inFlight = false;
      await client.close();
    }
  }
}
