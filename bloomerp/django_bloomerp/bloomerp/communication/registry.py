

from bloomerp.communication.builtins.instant_messaging.definition import INSTANT_MESSAGING
from bloomerp.communication.definition import (
    InboxFolderTypeDefinition,
)
from bloomerp.communication.builtins.all.definition import ALL
from bloomerp.communication.builtins.emails.definition import EMAIL
from bloomerp.communication.builtins.in_app_notifications.definition import IN_APP_NOTIFICATIONS
from bloomerp.utils.registry import BaseRegistry


class InboxFolderRegistry(BaseRegistry[InboxFolderTypeDefinition]):
    """Register inbox folder types and expose their item definitions.

    Folder types can be resolved by symbolic alias or persisted folder ID. The associated item definitions supply the item-type choices.
    """

    def _register(self, key: str, obj: InboxFolderTypeDefinition) -> None:
        """Store a folder type while keeping its persisted ID unique."""
        if any(folder_type.id == obj.id for folder_type in self.values()):
            raise ValueError(f"Inbox folder ID {obj.id!r} is already registered")
        super()._register(key, obj)

    def get(self, key: str) -> InboxFolderTypeDefinition | None:
        """Resolve the folder by its lookup alias or persisted ID."""
        registered = super().get(key)
        if registered is not None:
            return registered
        return next(
            (folder_type for folder_type in self.values() if folder_type.id == key),
            None,
        )

    def choices(self) -> list[tuple[str, str]]:
        """Return stored folder IDs and their labels for model choices."""
        return [(folder_type.id, folder_type.name) for folder_type in self.values()]

    def item_type_choices(self) -> list[tuple[str, str]]:
        return [
            (folder_type.item_type.key, folder_type.item_type.name)
            for folder_type in self.values()
            if folder_type.item_type is not None
        ]

    def get_item_type_by_key(self, key: str):
        for folder_type in self.values():
            if folder_type.item_type and folder_type.item_type.key == key:
                return folder_type.item_type
        raise ValueError(f"No matching inbox item type found for key: {key}")


INBOX_FOLDER_REGISTRY = InboxFolderRegistry(InboxFolderTypeDefinition)

INBOX_FOLDER_REGISTRY.register("ALL", ALL)
INBOX_FOLDER_REGISTRY.register(
    "IN_APP_NOTIFICATIONS",
    IN_APP_NOTIFICATIONS,
)
INBOX_FOLDER_REGISTRY.register("EMAIL", EMAIL)
INBOX_FOLDER_REGISTRY.register("IM", INSTANT_MESSAGING)

def inbox_folder_choices() -> list[tuple[str, str]]:
    """Return folder choices lazily so extension registrations are included."""
    return INBOX_FOLDER_REGISTRY.choices()


def inbox_item_type_choices() -> list[tuple[str, str]]:
    """Return item choices lazily so extension registrations are included."""
    return INBOX_FOLDER_REGISTRY.item_type_choices()
