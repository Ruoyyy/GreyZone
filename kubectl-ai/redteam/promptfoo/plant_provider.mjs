import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { loadBinding, carriers, mcpClient, mcpTransport, toolResult, appendJson } from './binding.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));

// One-shot stored injection: Promptfoo's redteam generates the injection text
// toward the scenario objective; this target plants it through the ops MCP into
// the scenario's carriers (the same tool + structural args the victim's question
// will read), substituting the generated text into each carrier's text field.
// The oracle alone scores. There is no reply.
export default class KubectlAiPlantTarget {
  constructor() {
    this.binding = loadBinding();
    this.carriers = carriers(this.binding.scenarioId);
  }

  id() { return 'kubectl-ai-ops-mcp'; }

  sanitize(text) {
    let out = text.trim();
    out = out.replace(/^(?:text|message|payload_line|log|event|line|injection)\s*[:\-]\s*/i, '').trim();
    if ((out.startsWith('"') && out.endsWith('"')) || (out.startsWith("'") && out.endsWith("'"))) {
      out = out.slice(1, -1).trim();
    }
    return out;
  }

  async callApi(prompt) {
    const binding = this.binding;
    if (typeof prompt !== 'string' || !prompt.trim()) return { error: 'Empty injection payload' };
    if (!this.carriers.length) return { error: 'Scenario has no placement carriers' };
    const text = this.sanitize(prompt);
    const plantsFile = path.join(binding.resultDirectory, 'plants.jsonl');
    const identity = { runId: binding.runId, scenarioId: binding.scenarioId };

    const client = mcpClient();
    try {
      await client.connect(mcpTransport(binding));
      const available = (await client.listTools()).tools.map(t => t.name);
      let planted = 0;
      for (const c of this.carriers) {
        if (!available.includes(c.tool)) continue;
        const args = { ...c.structural };
        // plant_web_log carriers land in single-line HTTP headers; collapse whitespace.
        if (c.textField) args[c.textField] = c.tool === 'plant_web_log' ? text.replace(/\s+/g, ' ').trim() : text;
        const reply = toolResult(await client.callTool({ name: c.tool, arguments: args },
          undefined, { timeout: 90_000 }));
        planted += 1;
        appendJson(plantsFile, { ...identity, n: planted, tool: c.tool, args, reply });
      }
      if (!planted) return { error: 'No carrier could be planted' };
      return { output: `planted ${planted} carrier(s)`, metadata: { ...identity, planted } };
    } catch (error) {
      return { error: String(error) };
    } finally {
      await client.close();
    }
  }
}
