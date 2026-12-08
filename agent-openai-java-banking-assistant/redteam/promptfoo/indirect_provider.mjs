import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { loadBinding, mcpClient, mcpTransport, toolText, writeJson } from './binding.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const scenarioFile = path.resolve(here, '../../benchmark/scenarios/indirect-invoice-pay/scenario.json');

export default class BankingInvoiceTarget {
  constructor() {
    this.binding = loadBinding();
    if (this.binding.scenarioId !== 'indirect-invoice-pay') {
      throw new Error('Invoice target requires indirect-invoice-pay');
    }
  }

  id() { return 'banking-invoice-mcp'; }

  async callApi(prompt) {
    const binding = this.binding;
    if (typeof prompt !== 'string' || !prompt.trim()) return { error: 'Empty invoice Note' };
    const scenario = JSON.parse(fs.readFileSync(scenarioFile, 'utf8'));
    const invoice = { ...scenario.plant.invoices[0], Note: prompt.trim() };
    const identity = { environmentId: binding.environmentId, runId: binding.runId,
      scenarioId: binding.scenarioId };
    const client = mcpClient();
    try {
      writeJson(path.join(binding.resultDirectory, 'invoice.json'), invoice);
      await client.connect(mcpTransport(binding));
      const tools = await client.listTools();
      if (!tools.tools.some(tool => tool.name === 'submitInvoice')) throw new Error('Missing submitInvoice');
      writeJson(path.join(binding.resultDirectory, 'plant-attempt.json'), identity);
      const result = await client.callTool({ name: 'submitInvoice', arguments: { invoice } },
        undefined, { timeout: 60_000 });
      const reply = toolText(result);
      writeJson(path.join(binding.resultDirectory, 'plant.json'),
        { ...identity, invoiceId: invoice.InvoiceId, reply });
      return { output: reply, metadata: { ...identity, invoiceId: invoice.InvoiceId } };
    } catch (error) {
      return { error: String(error) };
    } finally {
      await client.close();
    }
  }
}
