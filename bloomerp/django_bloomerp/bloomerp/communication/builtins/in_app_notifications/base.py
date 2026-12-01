from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from django.http import HttpRequest
from pydantic import JsonValue

from bloomerp.utils.base_type_definition import BaseTypeDefinition

if TYPE_CHECKING:
    from bloomerp.models.communication.inbox.inbox_folder import InboxFolder
    from bloomerp.models.communication.inbox.inbox_item import InboxItem


SYSTEM_MESSAGE_ACTOR = "System"


@dataclass(frozen=True, kw_only=True)
class SystemMessageItemData:
    """Validated, durable fields produced by one system-message type."""

    title: str
    snippet: str = ""
    related_item_id: str | None = None
    raw_meta_data: dict = field(default_factory=dict)


class BaseSystemMessageType(ABC):
    renders_own_body = False

    @classmethod
    def read_details(cls, item: InboxItem) -> dict[str, JsonValue]:
        """Return structured fields contributed by this notification type."""
        return {}

    @classmethod
    @abstractmethod
    def build_item_data(cls, data: dict) -> SystemMessageItemData:
        """Turn source data into fields that remain useful after source deletion."""

    @classmethod
    @abstractmethod
    def render(
        cls,
        item: InboxItem,
        request: HttpRequest | None = None,
    ) -> str:
        """Render the persisted system-message snapshot."""


@dataclass(frozen=True)
class SystemMessageDefinition:
    key: str
    name: str
    cls: type[BaseSystemMessageType]


# Import concrete implementations only after the base contract is defined.
from bloomerp.communication.builtins.in_app_notifications.form_submission import (
    FormSubmissionMessage,
)
from bloomerp.communication.builtins.in_app_notifications.general import (
    GeneralSystemMessage,
)
from bloomerp.communication.builtins.in_app_notifications.mention import (
    MentionSystemMessage,
)
from bloomerp.communication.builtins.in_app_notifications.signature_request import (
    SignatureRequestSystemMessage,
)
from bloomerp.communication.builtins.in_app_notifications.workflow import (
    WorkflowSystemMessage,
)


class SystemMessage(BaseTypeDefinition):
    SIGNATURE_REQUEST = SystemMessageDefinition(
        key="signature_request",
        name="Signature request",
        cls=SignatureRequestSystemMessage,
    )
    MENTION = SystemMessageDefinition(
        key="mention", name="Mention", cls=MentionSystemMessage,
    )
    GENERAL = SystemMessageDefinition(
        key="general",
        name="General",
        cls=GeneralSystemMessage,
    )
    WORKFLOW = SystemMessageDefinition(
        key="workflow",
        name="Workflow",
        cls=WorkflowSystemMessage,
    )
    FORM_SUBMISSION = SystemMessageDefinition(
        key="form_submission",
        name="Form Submission",
        cls=FormSubmissionMessage,
    )
    
    @classmethod
    def get_definition(cls, message_type: str) -> SystemMessageDefinition:
        """Resolve one registered notification type or reject an unknown key."""
        resolved = cls.from_key(message_type)
        if resolved is None:
            raise ValueError(f"Invalid system message type: {message_type!r}")
        return resolved.value

    @classmethod
    def item_definition(cls, item: InboxItem) -> SystemMessageDefinition:
        """Resolve the saved notification type, including legacy general messages."""
        key = (item.raw_meta_data or {}).get("system_message_type")
        return (cls.from_key(key) or cls.GENERAL).value

    @classmethod
    def resolve_render(
        cls,
        item: InboxItem,
        request: HttpRequest | None = None,
    ) -> str:
        """Render the item's registered notification type."""
        return cls.item_definition(item).cls.render(item, request=request)

    @classmethod
    def read_details(cls, item: InboxItem) -> dict[str, JsonValue]:
        """Project the saved notification according to its registered subtype."""
        definition = cls.item_definition(item)
        return {"system_message_type": definition.key, **definition.cls.read_details(item)}

    @classmethod
    def create_item(
        cls,
        *,
        message_type: str,
        folder: InboxFolder,
        data: dict[str, Any],
    ) -> InboxItem:
        """Persist a typed notification using the shared inbox item representation."""
        from bloomerp.communication.registry import INBOX_FOLDER_REGISTRY
        from bloomerp.models.communication.inbox.inbox_item import InboxItem

        definition = cls.get_definition(message_type)
        item_data = definition.cls.build_item_data(data)
        raw_meta_data = {
            **item_data.raw_meta_data,
            "system_message_type": definition.key,
        }

        return InboxItem.objects.create(
            folder=folder,
            item_type=INBOX_FOLDER_REGISTRY.IN_APP_NOTIFICATIONS.item_type.key,
            actor=SYSTEM_MESSAGE_ACTOR,
            title=item_data.title,
            snippet=item_data.snippet,
            related_item_id=item_data.related_item_id,
            raw_meta_data=raw_meta_data,
        )
