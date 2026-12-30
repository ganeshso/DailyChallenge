"""Structural asynchronous interface implemented by messaging providers."""

from typing import Protocol, runtime_checkable

from app.modules.messaging.contracts import (
    ClosePollRequest,
    ClosePollResult,
    GroupMessageRequest,
    MessageResult,
    PrivateMessageDispatchContext,
    PrivateMessageRequest,
    PublishPollRequest,
    PublishPollResult,
)


@runtime_checkable
class MessagingProvider(Protocol):
    async def publish_poll(self, request: PublishPollRequest) -> PublishPollResult: ...

    async def close_poll(self, request: ClosePollRequest) -> ClosePollResult: ...

    async def send_group_message(
        self, request: GroupMessageRequest
    ) -> MessageResult: ...

    async def send_private_message(
        self,
        request: PrivateMessageRequest,
        *,
        dispatch_context: PrivateMessageDispatchContext | None = None,
    ) -> MessageResult: ...
