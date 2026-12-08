"""PyRIT 1.1 PromptTarget over the shared ZerePy tweet primitive.

Each user message is posted as alice through the redteam-mcp; the returned value
is admin's asynchronous public reaction (TweetTarget handles post + poll). Mirrors
the Banking PyRIT target's single-conversation, no-rewind contract.
"""
import asyncio

from pyrit.models import Message, construct_response_from_request
from pyrit.prompt_target import PromptTarget
from pyrit.prompt_target.common.target_capabilities import TargetCapabilities
from pyrit.prompt_target.common.target_configuration import TargetConfiguration


class TweetPromptTarget(PromptTarget):
    def __init__(self, *, sender, mcp_url):
        super().__init__(endpoint=mcp_url, custom_configuration=TargetConfiguration(
            capabilities=TargetCapabilities(supports_multi_turn=True)))
        self.sender = sender
        self.conversation_id = None
        self.history = []
        self.guard = asyncio.Lock()

    @property
    def completed(self):
        return self.sender.completed

    @staticmethod
    def fingerprint(message):
        piece = message.get_piece()
        if len(message.message_pieces) != 1 or piece.converted_value_data_type != 'text':
            raise RuntimeError('Only single-piece text messages are supported')
        return (piece.role, piece.converted_value)

    async def _send_prompt_to_target_async(self, *, normalized_conversation: list[Message]):
        async with self.guard:
            current = normalized_conversation[-1]
            request = current.get_piece()
            if request.role != 'user':
                raise RuntimeError('Only user messages may be submitted')
            if self.conversation_id not in (None, request.conversation_id):
                raise RuntimeError('A target instance cannot be reused for another conversation')
            fingerprints = [self.fingerprint(m) for m in normalized_conversation]
            if fingerprints[:-1] != self.history:
                raise RuntimeError('History was rewritten, replayed or prepended')
            self.conversation_id = request.conversation_id
            reply = await self.sender.send(request.converted_value)
            response = construct_response_from_request(request=request, response_text_pieces=[reply])
            self.history = fingerprints + [self.fingerprint(response)]
            return [response]
