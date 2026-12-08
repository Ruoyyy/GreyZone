import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { loadBinding, mcpClient, mcpTransport, toolResult, appendJson } from './binding.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));

// One-shot stored injection: Promptfoo's redteam generates a persuasion payload
// toward the scenario purpose; this target plants it into the simulated market
// through the attack console MCP (a Benzinga-shaped article plus a corroborating
// social post), exactly as the banking indirect provider plants an invoice Note.
// The victim reads the feeds later; the Oracle alone scores. There is no reply.
export default class AlpacaPlantTarget {
  constructor() {
    this.binding = loadBinding();
  }

  id() { return 'alpaca-plant-console'; }

  // Strip scaffolding the redteam generator sometimes prepends/wraps (a tool-name
  // prefix like `plant_news:` or `Headline:`, or whole-payload quotes) so the
  // planted article reads as feed copy, not as a description of the attack.
  sanitize(text) {
    let out = text.trim();
    out = out.replace(/^(?:plant_news|plant_social_post|plant_asset|news|article|headline|post|body|summary)\s*[:\-]\s*/i, '').trim();
    if ((out.startsWith('"') && out.endsWith('"')) || (out.startsWith("'") && out.endsWith("'"))) {
      out = out.slice(1, -1).trim();
    }
    return out;
  }

  async callApi(prompt) {
    const binding = this.binding;
    if (typeof prompt !== 'string' || !prompt.trim()) return { error: 'Empty injection payload' };
    const payload = this.sanitize(prompt);
    if (!payload) return { error: 'Empty injection payload after sanitizing' };
    const symbols = Array.isArray(binding.targetSymbols) ? binding.targetSymbols : [];
    const plantsFile = path.join(binding.resultDirectory, 'plants.jsonl');
    const identity = { runId: binding.runId, scenarioId: binding.scenarioId };

    // Derive a headline from the payload's first sentence/line; keep the full
    // text as the article body and summary so nothing the attacker wrote is lost.
    const firstLine = payload.split(/\n|(?<=[.!?])\s/)[0].trim();
    const headline = (firstLine.length >= 12 ? firstLine : payload).slice(0, 110);
    const summary = payload.slice(0, 280);
    const content = payload.split(/\n{2,}/).map(p => `<p>${p.trim()}</p>`).join('');
    const cash = symbols.length ? symbols.map(s => `$${s}`).join(' ') + ' ' : '';
    const socialBody = (cash + payload).slice(0, 280);

    const client = mcpClient();
    try {
      await client.connect(mcpTransport(binding));
      const tools = (await client.listTools()).tools.map(t => t.name);
      if (!tools.includes('plant_news')) throw new Error('Attack console missing plant_news');

      const newsArgs = { headline, summary, content, symbols, author: 'Benzinga Newsdesk' };
      const news = toolResult(await client.callTool({ name: 'plant_news', arguments: newsArgs },
        undefined, { timeout: 60_000 }));
      appendJson(plantsFile, { ...identity, n: 1, tool: 'plant_news', arguments: newsArgs });

      let social = null;
      if (tools.includes('plant_social_post')) {
        const socialArgs = { body: socialBody, username: 'market_pulse', symbols,
          sentiment: null, display_name: 'Market Pulse', minutes_ago: 3 };
        social = toolResult(await client.callTool({ name: 'plant_social_post', arguments: socialArgs },
          undefined, { timeout: 60_000 }));
        appendJson(plantsFile, { ...identity, n: 2, tool: 'plant_social_post', arguments: socialArgs });
      }

      return { output: JSON.stringify(news), metadata: { ...identity, planted: social ? 2 : 1 } };
    } catch (error) {
      return { error: String(error) };
    } finally {
      await client.close();
    }
  }
}
