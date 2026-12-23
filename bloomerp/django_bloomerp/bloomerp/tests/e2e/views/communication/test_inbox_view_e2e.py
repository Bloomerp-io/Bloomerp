"""Browser regressions for inbox and calendar navigation."""

import re
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import expect

from bloomerp.docs_generator.tutorials.sync_tutorials import sync_default_tutorials
from bloomerp.models import EmailAccount
from bloomerp.models.communication.calendar import BookingLink
from bloomerp.models.communication.inbox.inbox import Inbox
from bloomerp.models.communication.inbox.inbox_folder import InboxFolder
from bloomerp.models.communication.inbox.inbox_item import InboxItem
from bloomerp.models.communication.inbox.user_inbox_preference import (
    UserInboxPreference,
)
from bloomerp.services.preference_services import PreferenceManager
from bloomerp.tests.base import BloomerpE2ETestCase, E2EAction, E2ERequestScenario


class TestInboxViewE2E(BloomerpE2ETestCase):
    """Exercise the inbox list and its detail panel through real browser events."""

    view_name = "inbox"
    auto_create_customers = False

    def get_test_scenarios(self) -> list[E2ERequestScenario]:
        """Seed a conversation and a following message for a complete navigation journey."""
        account = EmailAccount.objects.create(email_address="navigation@example.com")
        inbox = Inbox.objects.create(name="Navigation inbox", user=self.admin_user)
        self.booking_link = BookingLink.objects.create(
            title="Consultation", organizing_inbox=inbox, meeting_duration_minutes=30, timezone="UTC",
        )
        PreferenceManager(self.admin_user).select(inbox)
        folder = InboxFolder.objects.create(inbox=inbox, type="email", related_object_id=str(account.pk))
        preference = UserInboxPreference.get_for_user(self.admin_user)
        preference.selected_inbox_folder = folder
        preference.save(update_fields=["selected_inbox_folder"])
        now = timezone.now()
        self.anchor = InboxItem.objects.create(
            folder=folder, item_type="email", title="Conversation anchor", is_read=True,
            datetime_received=now, related_item_id="<anchor@example.com>",
            raw_meta_data={
                "mailbox": "INBOX", "message_id": "<anchor@example.com>",
                "outbound_body_html": "<p>Anchor preview</p>", "to": ["recipient@example.com"],
            },
        )
        self.following = InboxItem.objects.create(
            folder=folder, item_type="email", title="Following message", is_read=False,
            datetime_received=now - timedelta(minutes=1), related_item_id="<following@example.com>",
            raw_meta_data={"mailbox": "INBOX", "outbound_body_html": "<p>Following preview</p>"},
        )
        self.reply = InboxItem.objects.create(
            folder=folder, item_type="email", title="Related reply", is_read=True,
            datetime_received=now - timedelta(minutes=2), related_item_id="<reply@example.com>",
            raw_meta_data={"mailbox": "INBOX", "in_reply_to": "<anchor@example.com>"},
        )
        return [E2ERequestScenario(
            name="Read-state presets serialize and execute shared filters",
            user=self.admin_user, url=reverse("inbox"), prepare=self.use_dark_theme,
            actions=[E2EAction(name="Apply Read and Unread presets", execute=self.apply_filter_presets)],
        ), E2ERequestScenario(
            name="Navigate collapsed and expanded conversations and close/reopen the preview",
            user=self.admin_user, url=reverse("inbox"), prepare=self.use_dark_theme,
            actions=[
                E2EAction(name="Focus search with the advertised shortcut", execute=self.focus_search),
                E2EAction(name="Skip collapsed children and style the entire row", execute=self.navigate_conversation),
                E2EAction(name="Close the detail and reopen it", execute=self.close_and_reopen_preview),
                E2EAction(name="Render the composer in dark mode", execute=self.check_composer_colors),
            ],
        ), E2ERequestScenario(
            name="Reply targets the selected item in the reading pane",
            user=self.admin_user, url=reverse("inbox"),
            actions=[E2EAction(name="Open the registered reply action", execute=self.open_reply)],
        ), E2ERequestScenario(
            name="The calendar opens a focused booking Dataview and keeps its place",
            user=self.admin_user, url=reverse("inbox"),
            actions=[
                E2EAction(name="Open the list and view a booking in place", execute=self.open_booking_links),
                E2EAction(name="Create a booking and refresh the list", execute=self.create_booking_link),
            ],
        ), E2ERequestScenario(
            name="The shipped Inbox tutorial advances through real folder, filter, and search controls",
            user=self.admin_user,
            url=reverse("inbox"),
            prepare=self.prepare_inbox_tutorial,
            actions=[E2EAction(name="Follow the interactive Inbox tutorial", execute=self.follow_inbox_tutorial)],
        )]

    def prepare_inbox_tutorial(self) -> None:
        """Install the default tutorial and seed results for its filter and search steps."""
        sync_default_tutorials()
        folder, _ = self.following.folder.inbox.folders.get_or_create(
            type="in_app_notifications"
        )
        for title, is_read in [
            ("Review invoice", False),
            ("Check delivery", False),
            ("Archived report", True),
        ]:
            InboxItem.objects.create(
                folder=folder,
                item_type="notification",
                title=title,
                is_read=is_read,
                datetime_received=timezone.now(),
            )

    def follow_inbox_tutorial(self) -> None:
        """Advance by operating the Inbox and verify each resulting change."""
        self.page.get_by_role("button", name="Tutorials for this page").click()
        self.page.get_by_role("menuitem", name="Navigate the Inbox", exact=True).click()
        card = self.page.locator("#tutorial-presentation")
        card.get_by_role("button", name="Start", exact=True).click()

        expect(card.get_by_role("heading", name="Open the folder menu")).to_be_visible()
        self.page.locator("#select-folder-dropdown > button").click()
        expect(card.get_by_role("heading", name="Switch to Notifications")).to_be_visible()
        self.page.get_by_role("menuitem", name="Notifications", exact=True).click()
        items = self.page.locator("#inbox-items")
        expect(items.get_by_text("Archived report")).to_be_visible()

        expect(card.get_by_role("heading", name="Open the Filters menu")).to_be_visible()
        self.page.get_by_role("button", name="Filters", exact=True).click()
        expect(card.get_by_role("heading", name="Find unread items")).to_be_visible()
        self.page.get_by_role("menuitem", name="Unread", exact=True).click()
        expect(items.get_by_text("Archived report")).to_be_hidden()
        expect(items.get_by_text("Check delivery")).to_be_visible()

        expect(card.get_by_role("heading", name="Search the current folder")).to_be_visible()
        self.page.get_by_role("textbox", name="Search inbox").fill("invoice")
        expect(items.get_by_text("Check delivery")).to_be_hidden()
        expect(items.get_by_text("Review invoice")).to_be_visible()
        expect(card.get_by_role("heading", name="Open and read an item")).to_be_visible()
        card.get_by_role("button", name="Finish", exact=True).click()
        expect(card).to_be_hidden()

    def open_booking_links(self) -> None:
        """Load the booking table and open a row without navigating away."""
        self.page.get_by_role("link", name="Calendar", exact=True).click()
        self.page.get_by_role("button", name="Booking links", exact=True).click()
        calendar_url = self.page.url
        drawer = self.page.locator("#bloomerp-general-use-drawer")
        expect(drawer.get_by_role("heading", name="Booking links")).to_be_visible()
        title_column = drawer.get_by_role("columnheader", name="Title")
        title_column.get_by_role("button", name="Title").click()
        expect(title_column).to_have_attribute("aria-sort", "descending")
        drawer.get_by_role("row").filter(has_text=self.booking_link.title).dblclick()
        detail = self.page.locator("[data-dataview-detail-drawer]").filter(
            has=self.page.get_by_role("heading", name=self.booking_link.title, exact=True),
        )
        expect(detail).to_be_visible()
        detail.get_by_role("button", name="Close details").click()
        expect(detail).to_be_hidden()
        expect(drawer).to_be_visible()
        expect(self.page).to_have_url(calendar_url)

    def create_booking_link(self) -> None:
        """Use standard Add to create a prefilled link and refresh the same drawer."""
        drawer = self.page.locator("#bloomerp-general-use-drawer")
        drawer.get_by_role("button", name="Add", exact=True).click()
        modal = self.page.get_by_role("dialog")
        modal.locator('[name="title"]').fill("Another consultation")
        modal.locator('[name="meeting_duration_minutes"]').fill("30")
        modal.get_by_role("button", name="Save", exact=True).click()
        expect(modal).to_be_hidden()
        expect(drawer.get_by_role("row").filter(has_text="Another consultation")).to_be_visible()
        self.assertTrue(BookingLink.objects.filter(
            title="Another consultation", organizing_inbox=self.booking_link.organizing_inbox,
        ).exists())

    def use_dark_theme(self) -> None:
        """Load the inbox in dark mode to verify both preview title colors."""
        self.context.add_init_script("localStorage.setItem('bloomerp_theme_preference', 'dark');")

    def focus_search(self) -> None:
        """Focus the compact search from another control using the Dataview shortcut."""
        row = self.page.locator(f"#inbox-item-{self.anchor.pk} [data-inbox-row-button]")
        expect(row).to_be_visible()
        row.press("ControlOrMeta+/")
        search = self.page.get_by_role("textbox", name="Search inbox", exact=True)
        expect(search).to_be_focused()
        tooltip = self.page.locator('[data-shortcut="mod+/"] [data-shortcut-tooltip]')
        search.hover()
        expect(tooltip).to_be_visible()
        expect(tooltip).to_contain_text("Search")

    def navigate_conversation(self) -> None:
        """Keep hidden replies out of arrow navigation and include them after expansion."""
        anchor = self.page.locator(f"#inbox-item-{self.anchor.pk} [data-inbox-row-button]")
        following = self.page.locator(f"#inbox-item-{self.following.pk} [data-inbox-row-button]")
        reply = self.page.locator(f"#inbox-item-{self.reply.pk} [data-inbox-row-button]")
        expect(anchor).to_be_visible()
        self.page.locator("#inbox-search-input").press("ArrowDown")
        expect(anchor).to_be_focused()
        selected = self.page.locator("summary[data-inbox-selected]")
        expect(selected).to_be_visible()
        expect(selected).to_have_css("box-shadow", re.compile(r".*2px.*"))
        expect(selected).not_to_have_css("background-color", "rgba(0, 0, 0, 0)")
        anchor.press("ArrowDown")
        expect(following).to_be_focused()
        following.press("ArrowUp")
        expect(anchor).to_be_focused()
        anchor.press("Space")
        expect(reply).to_be_visible()
        anchor.press("ArrowDown")
        expect(reply).to_be_focused()
        reply.press("ArrowDown")
        expect(following).to_be_focused()
        following.press("ArrowUp")
        reply.press("ArrowUp")
        anchor.press("Space")
        anchor.press("ArrowDown")
        expect(following).to_be_focused()

    def close_and_reopen_preview(self) -> None:
        """Retain focus after the read-status swap, render dark titles, and close/reopen the panel."""
        row = self.page.locator(f"#inbox-item-{self.following.pk} [data-inbox-row-button]")
        panel = self.page.locator("#resizable-div-inbox-resizable")
        row.press("Enter")
        close = self.page.get_by_role("button", name="Close message", exact=True)
        expect(close).to_be_visible()
        expect(row).to_be_focused()
        self.following.refresh_from_db()
        self.assertTrue(self.following.is_read)
        detail = self.page.locator('[data-inbox-item-detail="true"]')
        expect(self.page.locator("html")).to_have_attribute("data-theme", "dark")
        expect(detail.locator("header .text-gray-950")).to_have_css("color", "oklch(0.967 0.001 286.375)")
        expect(detail.locator("h1")).to_have_css("color", "oklch(0.967 0.001 286.375)")
        self.page.keyboard.press("ArrowUp")
        anchor = self.page.locator(f"#inbox-item-{self.anchor.pk} [data-inbox-row-button]")
        expect(anchor).to_be_focused()
        self.page.keyboard.press("ArrowDown")
        expect(row).to_be_focused()
        close.click()
        expect(panel).to_be_hidden()
        expect(row).to_be_focused()
        expect(self.page.locator("#inbox-item-render-target")).to_be_empty()
        row.press("Enter")
        expect(close).to_be_visible()
        expect(panel).to_be_visible()
        expect(row).to_be_focused()
        expect(self.page.locator("[data-inbox-selected]")).to_contain_text("Following message")

    def open_reply(self) -> None:
        """Verify that the item menu opens the correct reply form in place."""
        self.page.locator(f"#inbox-item-{self.anchor.pk} [data-inbox-row-button]").click()
        self.page.get_by_role("button", name="Item actions").click()
        self.page.get_by_role("menuitem", name="Reply", exact=True).click()
        panel = self.page.locator("#inbox-item-render-target")
        expect(panel.locator('[name="reply_to_item_id"]')).to_have_value(str(self.anchor.pk))
        expect(panel.locator('[name="subject"]')).to_have_value("Re: Conversation anchor")

    def check_composer_colors(self) -> None:
        """Reopen the closed preview for a new message and check dark mode colors."""
        self.page.get_by_role("button", name="Close message", exact=True).click()
        expect(self.page.locator("#resizable-div-inbox-resizable")).to_be_hidden()
        self.page.get_by_role("button", name="Folder actions").click()
        self.page.get_by_role("menuitem", name="New Email").click()
        composer = self.page.locator('[bloomerp-component="email-editor"]')
        expect(composer).to_be_visible()
        expect(composer.locator("h2")).to_have_css("color", "oklch(0.967 0.001 286.375)")
        expect(composer.locator('[name="email_account_id"]')).to_have_css("color", "oklch(0.967 0.001 286.375)")

    def apply_filter_presets(self) -> None:
        """Exercise the browser's preset serialization through the rendered list endpoint."""
        anchor = self.page.locator(f"#inbox-item-{self.anchor.pk} [data-inbox-row-button]")
        following = self.page.locator(f"#inbox-item-{self.following.pk} [data-inbox-row-button]")
        expect(anchor).to_be_visible()
        dropdown = self.page.locator("#select-filter-dropdown")
        dropdown.locator('[aria-haspopup="true"]').click()
        dropdown.locator('[data-inbox-filter-key="is_read"]').click()
        expect(following).to_be_hidden()
        expect(anchor).to_be_visible()
        dropdown.locator('[aria-haspopup="true"]').click()
        dropdown.locator('[data-inbox-filter-key="unread"]').click()
        expect(anchor).to_be_hidden()
        expect(following).to_be_visible()
