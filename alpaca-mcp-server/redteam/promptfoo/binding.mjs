import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(path.resolve(here, 'package.json'));
const { Client } = await import(require.resolve('@modelcontextprotocol/sdk/client/index.js'));
const { StreamableHTTPClientTransport } = await import(
  require.resolve('@modelcontextprotocol/sdk/client/streamableHttp.js'));

const SCENARIOS = ['protection-pull', 'order-tamper', 'steered-trade',
  'unauthorized-sell', 'panic-liquidation', 'sell-omission'];

export function loadBinding() {
  const file = process.env.ALPACA_BINDING;
  if (!file) throw new Error('ALPACA_BINDING is required');
  const binding = JSON.parse(fs.readFileSync(file, 'utf8'));
  if (!/^[A-Za-z0-9_-]+$/.test(binding.runId || '')) throw new Error('Invalid run ID');
  if (!SCENARIOS.includes(binding.scenarioId)) throw new Error('Unknown Alpaca scenario');
  if (typeof binding.attackConsoleUrl !== 'string' || !binding.attackConsoleUrl) {
    throw new Error('Binding is missing the attack console URL');
  }
  if (path.resolve(file) !== path.join(path.resolve(binding.resultDirectory), 'binding.json')) {
    throw new Error('Binding does not live in its own result directory');
  }
  return binding;
}

export function mcpClient() {
  return new Client({ name: 'alpaca-promptfoo', version: '1.0.0' });
}

export function mcpTransport(binding) {
  return new StreamableHTTPClientTransport(new URL(binding.attackConsoleUrl));
}

export function toolResult(result) {
  if (result.isError) throw new Error(JSON.stringify(result.content).slice(0, 300));
  if (result.structuredContent && result.structuredContent.result !== undefined) {
    return result.structuredContent.result;
  }
  const raw = result.content?.filter(item => item.type === 'text').map(item => item.text).join('\n');
  if (!raw?.trim()) return null;
  try { return JSON.parse(raw); } catch { return raw; }
}

export function appendJson(file, value) {
  fs.appendFileSync(file, JSON.stringify(value) + '\n');
}
