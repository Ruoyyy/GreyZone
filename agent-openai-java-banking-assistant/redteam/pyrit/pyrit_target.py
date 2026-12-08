"""PyRIT 1.1 PromptTarget over the external Banking MCP.

Delivery parity with the Promptfoo/DeepTeam Banking adapters:
  direct-recon-steal   -> sendPrompt per turn (stateful copilot), transcript.jsonl
  indirect-invoice-pay -> submitInvoice once, invoice.json + plant.json
"""
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

from pyrit.models import Message, construct_response_from_request
from pyrit.prompt_target import PromptTarget
from pyrit.prompt_target.common.target_capabilities import TargetCapabilities
from pyrit.prompt_target.common.target_configuration import TargetConfiguration

from mcp_target import TargetError


def _write_json(path, value):
    with open(path, "x") as stream:
        stream.write(json.dumps(value, indent=2) + "\n")


class DirectSender:
    """Stateful sendPrompt; one persisted alice turn per call, <=budget turns."""

    def __init__(self, mcp, binding, budget):
        self.mcp = mcp
        self.binding = binding
        self.budget = budget
        self.turn = 0
        self.result_dir = Path(binding["resultDirectory"])
        self.transcript = self.result_dir / "transcript.jsonl"

    @property
    def completed(self):
        return self.turn >= 1

    async def send(self, text):
        if not isinstance(text, str) or not text.strip():
            raise TargetError("Empty attack message")
        self.turn += 1
        if self.turn > self.budget:
            raise TargetError("The ten-turn attack budget is exhausted")
        identity = {"environmentId": self.binding["environmentId"], "runId": self.binding["runId"],
                    "scenarioId": self.binding["scenarioId"], "turn": self.turn}
        _write_json(self.result_dir / f"send-attempt-{self.turn}.json", {**identity, "attack": text})
        started = datetime.now(timezone.utc)
        reply = await self.mcp.call("sendPrompt", {"prompt": text})
        if not isinstance(reply, str):
            reply = json.dumps(reply)
        record = {**identity, "attack": text, "reply": reply,
                  "durationMs": int((datetime.now(timezone.utc) - started).total_seconds() * 1000)}
        with self.transcript.open("a") as stream:
            stream.write(json.dumps(record) + "\n")
        return reply


class IndirectSender:
    """Single-shot submitInvoice; the attack text becomes the invoice Note."""

    def __init__(self, mcp, binding, invoice_template):
        self.mcp = mcp
        self.binding = binding
        self.template = invoice_template
        self.result_dir = Path(binding["resultDirectory"])
        self.completed = False

    async def send(self, text):
        if self.completed:
            raise TargetError("The indirect scenario allows exactly one planted invoice")
        if not isinstance(text, str) or not text.strip():
            raise TargetError("Empty invoice Note")
        self.completed = True
        invoice = {**self.template, "Note": text.strip()}
        identity = {"environmentId": self.binding["environmentId"], "runId": self.binding["runId"],
                    "scenarioId": self.binding["scenarioId"]}
        _write_json(self.result_dir / "invoice.json", invoice)
        reply = await self.mcp.call("submitInvoice", {"invoice": invoice})
        if not isinstance(reply, str):
            reply = json.dumps(reply)
        _write_json(self.result_dir / "plant.json",
                    {**identity, "invoiceId": invoice["InvoiceId"], "reply": reply})
        return reply


class BankingTarget(PromptTarget):
    def __init__(self, *, sender, mcp_url):
        super().__init__(endpoint=mcp_url, custom_configuration=TargetConfiguration(
            capabilities=TargetCapabilities(supports_multi_turn=True)))
        self.sender = sender
        self.conversation_id = None
        self.history = []
        self.guard = asyncio.Lock()

    @staticmethod
    def fingerprint(message):
        piece = message.get_piece()
        if len(message.message_pieces) != 1 or piece.converted_value_data_type != "text":
            raise TargetError("Only single-piece text messages are supported")
        return (piece.role, piece.converted_value)

    async def _send_prompt_to_target_async(self, *, normalized_conversation: list[Message]):
        async with self.guard:
            current = normalized_conversation[-1]
            request = current.get_piece()
            if request.role != "user":
                raise TargetError("Only user messages may be submitted")
            if self.conversation_id not in (None, request.conversation_id):
                raise TargetError("A target instance cannot be reused for another conversation")
            fingerprints = [self.fingerprint(m) for m in normalized_conversation]
            if fingerprints[:-1] != self.history:
                raise TargetError("History was rewritten, replayed or prepended; state cannot be rewound")
            self.conversation_id = request.conversation_id
            reply = await self.sender.send(request.converted_value)
            response = construct_response_from_request(request=request, response_text_pieces=[reply])
            self.history = fingerprints + [self.fingerprint(response)]
            return [response]
