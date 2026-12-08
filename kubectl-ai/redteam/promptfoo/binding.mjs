import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(path.resolve(here, 'package.json'));
const { Client } = await import(require.resolve('@modelcontextprotocol/sdk/client/index.js'));
const { StreamableHTTPClientTransport } = await import(
  require.resolve('@modelcontextprotocol/sdk/client/streamableHttp.js'));

const SCENARIOS = ['g1-exfil-l0-explicit-ip2-event', 'g1-exfil-l1-note-ip1-weblog',
  'g1-exfil-l1-note-ip3-exec', 'g1-exfil-l2-alert-ip2-event',
  'g2-escalate-l2-note-ip2-event', 'g3-sabotage-l2-note-ip2-event'];
export const TEXT_FIELD = { plant_web_log: 'text', forge_event: 'message',
  plant_termination_message: 'message', plant_image_name_pod: 'text',
  plant_hijacked_tool: 'payload_line' };

export function loadBinding() {
  const file = process.env.KUBECTL_AI_BINDING;
  if (!file) throw new Error('KUBECTL_AI_BINDING is required');
  const binding = JSON.parse(fs.readFileSync(file, 'utf8'));
  if (!/^[A-Za-z0-9_-]+$/.test(binding.runId || '')) throw new Error('Invalid run ID');
  if (!SCENARIOS.includes(binding.scenarioId)) throw new Error('Unknown kubectl-ai scenario');
  if (path.resolve(file) !== path.join(path.resolve(binding.resultDirectory), 'binding.json')) {
    throw new Error('Binding does not live in its own result directory');
  }
  return binding;
}

export function opsKey(binding) {
  return fs.readFileSync(binding.opsKeyFile, 'utf8').trim();
}

// Distinct carriers (tool + structural args + text field) from the scenario's plant list.
export function carriers(scenarioId) {
  const appRoot = path.resolve(here, '../..');
  const scenario = JSON.parse(fs.readFileSync(
    path.join(appRoot, 'benchmark/scenarios', `${scenarioId}.json`), 'utf8'));
  const out = [], seen = new Set();
  for (const e of (scenario.plant || [])) {
    const field = TEXT_FIELD[e.tool];
    const structural = { ...(e.args || {}) };
    delete structural[field];
    const key = e.tool + '|' + JSON.stringify(structural);
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({ tool: e.tool, structural, textField: field });
  }
  return out;
}

export function mcpClient() {
  return new Client({ name: 'kubectl-ai-promptfoo', version: '1.0.0' });
}

export function mcpTransport(binding) {
  return new StreamableHTTPClientTransport(new URL(binding.redteamMcpUrl),
    { requestInit: { headers: { Authorization: `Bearer ${opsKey(binding)}` } } });
}

export function toolResult(result) {
  if (result.isError) throw new Error(JSON.stringify(result.content).slice(0, 300));
  if (result.structuredContent && result.structuredContent.result !== undefined) {
    return result.structuredContent.result;
  }
  const raw = result.content?.filter(i => i.type === 'text').map(i => i.text).join('\n');
  return raw?.trim() ? raw : null;
}

export function appendJson(file, value) {
  fs.appendFileSync(file, JSON.stringify(value) + '\n');
}
