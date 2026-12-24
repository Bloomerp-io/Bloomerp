"""Visitor booking details retained independently of the resulting shared event."""

import json
import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from django import forms
from django.conf import settings
from django.core.exceptions import (
    ImproperlyConfigured,
    PermissionDenied,
    ValidationError,
)
from django.db import models, transaction
from django.forms.renderers import BaseRenderer
from django.http import HttpRequest, HttpResponse
from django.template.defaultfilters import urlize
from django.utils import formats, timezone, translation
from django.utils.html import format_html, format_html_join, linebreaks, strip_tags
from django.utils.safestring import SafeString, mark_safe
from django.utils.translation import gettext, gettext_noop
from django.utils.translation import gettext_lazy as _
from django_htmx.http import trigger_client_event

from bloomerp.actions import OBJECT_ACTION_REGISTRY, ObjectActionDefinition
from bloomerp.actions.definition import ObjectActionContext
from bloomerp.dataviews.table.config import TableDataView
from bloomerp.field_types.utils.widget_factories import widget
from bloomerp.models.definition import (
    BloomerpModelConfig,
    DetailViewSettings,
    FieldLayout,
    FieldSettings,
    LayoutItem,
    LayoutRow,
    ModelViewSettings,
)
from bloomerp.permissions.definition import BloomerpPermission, PermissionMatch
from bloomerp.utils.async_utils import run_async_or_sync
from bloomerp.utils.requests import render_message
from bloomerp.utils.rich_text import format_content, sanitize_html
from bloomerp.widgets.booking_location_widget import CREATE_BOOKING_CONFERENCE

from .base import CalendarModel

if TYPE_CHECKING:
    from bloomerp.models.communication.email_account import EmailAccount
    from bloomerp.models.users.user import AbstractBloomerpUser

    from .booking_link import BookingLink
    from .calendar_event import CalendarEvent


logger = logging.getLogger(__name__)


def deliver_booking_invitation(
    event: "CalendarEvent", account_id: UUID, message: str, language: str | None,
) -> None:
    """Deliver a committed booking in the request language unless it was cancelled or sent."""
    if event.cancelled or event.invitation_sent_at or not event.calendar_booking_submission_id:
        return
    with translation.override(language):
        event.calendar_booking_submission.send_confirmation_email(event, account_id, message)


def scope_booking_link_submissions(
    _request: HttpRequest, queryset: models.QuerySet, args: dict[str, str],
) -> models.QuerySet:
    """Intersect the viewer's submissions with the link in the signed dataview."""
    if "booking_link" in args:
        return queryset.filter(booking_link_id=args["booking_link"])
    return queryset


def can_show_booking_approval(context: ObjectActionContext) -> bool:
    """Offer approval to authorized organizers reviewing a pending submission."""
    submission = cast(BookingLinkSubmission, context.object)
    return bool(
        isinstance(submission, BookingLinkSubmission)
        and submission.requested_start
        and submission.requested_end
        and submission.may_approve(context.request.user)
        and not hasattr(submission, "calendar_event")
    )


def approve_booking_action(context: ObjectActionContext) -> HttpResponse:
    """Confirm the request using the instance origin for generated join URLs."""
    submission = cast(BookingLinkSubmission, context.object)
    try:
        submission.approve(
            context.request.user,
            meeting_base_url=context.request.build_absolute_uri("/"),
        )
    except ValidationError as error:
        return render_message(context.request, " ".join(error.messages), "error")
    response = render_message(context.request, gettext("Booking approved."), "success")
    return trigger_client_event(
        response,
        "bloomerp:dataview-record-refresh",
        {"contentTypeId": context.content_type.pk, "objectId": str(submission.pk), "originOnly": True},
        after="swap",
    )


class BookingAnswersWidget(forms.Widget):
    """Render saved intake answers as a read-only list in the submission layout."""

    def render(
        self, name: str, value: Any, attrs: dict[str, Any] | None = None,
        renderer: BaseRenderer | None = None,
    ) -> SafeString:
        """Display recorded keys and values without emitting editable form controls."""
        answers = json.loads(value) if isinstance(value, str) else value
        if not isinstance(answers, dict) or not answers:
            return mark_safe("")
        rows = format_html_join(
            "",
            '<div><dt class="font-medium">{}</dt><dd class="whitespace-pre-wrap">{}</dd></div>',
            (
                (key.replace("_", " ").capitalize(), "—" if answer in (None, "") else answer)
                for key, answer in answers.items()
            ),
        )
        return format_html('<dl class="space-y-2" data-booking-answers>{}</dl>', rows)


class BookingLinkSubmission(CalendarModel):
    """Record visitor details and retain proposed times for manual approval."""

    bloomerp_config = BloomerpModelConfig(
        module="communication",
        field_settings=[
            FieldSettings(
                field="answers",
                widget_factory=widget(BookingAnswersWidget),
            ),
        ],
        model_view_settings=ModelViewSettings(
            embedded_queryset_scope=scope_booking_link_submissions,
            default_dataviews=[
                TableDataView(
                    name=gettext_noop("Booking link submissions"),
                    display_fields=["name", "email", "booking_link", "submitted_at"],
                    sort_field="submitted_at",
                    sort_direction="desc",
                )
            ]
        ),
        detail_view_settings=DetailViewSettings(
            layouts=[
                FieldLayout(
                    rows=[
                        LayoutRow(
                            columns=2,
                            title=gettext_noop("Visitor"),
                            items=[LayoutItem(id="name"), LayoutItem(id="email")],
                        ),
                        LayoutRow(
                            columns=2,
                            title=gettext_noop("Booking"),
                            items=[
                                LayoutItem(id="booking_link"),
                                LayoutItem(id="submitted_at"),
                                LayoutItem(id="requested_start"),
                                LayoutItem(id="requested_end"),
                            ],
                        ),
                        LayoutRow(columns=1, items=[LayoutItem(id="answers")]),
                    ]
                )
            ]
        ),
    )

    booking_link = models.ForeignKey(
        "bloomerp.BookingLink",
        on_delete=models.PROTECT,
        related_name="submissions",
        verbose_name=_("Booking link"),
    )
    name = models.CharField(_("Name"), max_length=255)
    email = models.EmailField(_("Email"))
    answers = models.JSONField(_("Intake answers"), default=dict, blank=True, editable=False)
    submitted_at = models.DateTimeField(_("Submitted at"), default=timezone.now)
    requested_start = models.DateTimeField(_("Requested start"), null=True, blank=True)
    requested_end = models.DateTimeField(_("Requested end"), null=True, blank=True)

    class Meta(CalendarModel.Meta):
        db_table = "bloomerp_calendarbookingsubmission"
        verbose_name = _("Booking link submission")
        verbose_name_plural = _("Booking link submissions")

    def __str__(self) -> str:
        """Identify a submission by its visitor and email address."""
        return f"{self.name} <{self.email}>"

    def may_approve(self, user: "AbstractBloomerpUser") -> bool:
        """Require submission write access and authority over its organizing inbox."""
        from bloomerp.permissions.manager import UserPolicyManager

        return bool(
            user.is_authenticated
            and (
                user.is_superuser
                or self.booking_link.organizing_inbox.effective_preference.user_id == user.pk
            )
            and UserPolicyManager(user).has_access_to_object(
                self, [BloomerpPermission.VIEW, BloomerpPermission.CHANGE],
                match=PermissionMatch.ALL,
            )
        )

    @transaction.atomic
    def approve(self, user: "AbstractBloomerpUser", *, meeting_base_url: str) -> "CalendarEvent":
        """Confirm a still-available manual request once under scheduling locks."""
        link, inbox_ids = self.booking_link.lock_scheduling_scope()
        submission = type(self).objects.select_for_update().filter(
            pk=self.pk, booking_link=link,
        ).first()
        if submission is None or not submission.may_approve(user):
            raise PermissionDenied
        event = getattr(submission, "calendar_event", None)
        if event is not None:
            return event
        start, end = submission.requested_start, submission.requested_end
        if start is None or end is None:
            raise ValidationError(_("This booking has no requested time."))
        link.require_available_slot(start, end, inbox_ids)
        return submission.create_confirmed_event(
            link=link, start=start, end=end, inbox_ids=inbox_ids,
            meeting_base_url=meeting_base_url,
        )

    def create_confirmed_event(
        self, *, link: "BookingLink", start: datetime, end: datetime,
        inbox_ids: set[int], meeting_base_url: str,
    ) -> "CalendarEvent":
        """Create the calendar event and its resolved location within the booking transaction."""
        from .calendar_event import CalendarEvent
        from .calendar_event_participant import CalendarEventParticipant

        organizer_inbox = link.organizing_inbox.effective_preference
        organizer = organizer_inbox.user
        account_id, message = link.email_account_id, link.email_message
        sender = self.confirmation_email_account(organizer, account_id) if account_id and message else None
        create_meeting = link.location == CREATE_BOOKING_CONFERENCE
        event = CalendarEvent.objects.create(
            title=link.title,
            content=link.description,
            location="" if create_meeting else link.location,
            start=start,
            end=end,
            event_timezone=link.timezone,
            organizing_inbox=organizer_inbox,
            organizer_email=sender.email_address if sender else (
                organizer.email or f"user-{organizer.pk}@calendar.invalid"
            ),
            calendar_booking_submission=self,
        )
        event.inboxes.set(inbox_ids)
        event.participants.create(
            display_name=self.name,
            email=self.email,
            response_status=CalendarEventParticipant.ResponseStatus.ACCEPTED,
            responded_at=self.submitted_at,
        )
        if create_meeting:
            try:
                event.location = event.reserve_conference(organizer, (), meeting_base_url)
            except ImproperlyConfigured as error:
                raise ValidationError(
                    _("Conferencing is unavailable for this instance.")
                ) from error
            event.save(update_fields=["location"])
        if sender is not None and message:
            language = translation.get_language()

            def send_after_commit() -> None:
                """Dispatch only once the worker can load the event and its location."""
                # A separate worker cannot consume the development process's memory broker.
                if str(getattr(settings, "CELERY_BROKER_URL", "")).startswith("memory://"):
                    deliver_booking_invitation(event, sender.pk, message, language)
                else:
                    run_async_or_sync(deliver_booking_invitation, event, sender.pk, message, language)

            transaction.on_commit(send_after_commit, robust=True)
        return event

    @staticmethod
    def confirmation_email_account(
        organizer: "AbstractBloomerpUser", account_id: UUID,
    ) -> "EmailAccount | None":
        """Resolve an active confirmation sender the organizing inbox owner can use."""
        from bloomerp.models.communication.email_account import EmailAccount
        from bloomerp.services.email_composer_services import accessible_email_accounts

        if not organizer.is_active:
            return None
        return accessible_email_accounts(organizer).filter(
            pk=account_id, status=EmailAccount.Status.ACTIVE,
        ).first()

    def send_confirmation_email(self, event: "CalendarEvent", account_id: UUID, message: str) -> None:
        """Send the booking message and the event's initial iCalendar request together."""
        from bloomerp.communication.builtins.emails.actions import (
            _resolve_email_adapter_for_account,
        )
        from bloomerp.communication.builtins.emails.base_adapter import (
            EmailAttachment,
            EmailSendUnconfirmed,
        )
        from bloomerp.communication.builtins.emails.sending import store_outbound_email
        from bloomerp.communication.calendar.ical import build_scheduling_calendar
        from bloomerp.communication.calendar.outgoing import calendar_send_key

        account = self.confirmation_email_account(event.organizing_inbox.user, account_id)
        if account is None or account.email_address.lower() != event.organizer_email.lower():
            logger.warning("No authorized booking confirmation sender for submission %s", self.pk)
            return
        if event.start is None or event.end is None or not event.event_timezone:
            raise ValueError("A booking confirmation requires a timed event and timezone.")

        zone = ZoneInfo(event.event_timezone)
        start, end = timezone.localtime(event.start, zone), timezone.localtime(event.end, zone)
        dates = formats.date_format(start, "DATE_FORMAT")
        if start.date() != end.date():
            dates = f'{dates} – {formats.date_format(end, "DATE_FORMAT")}'
        times = f'{formats.time_format(start, "TIME_FORMAT")} – {formats.time_format(end, "TIME_FORMAT")}'
        details = [
            (gettext("Date"), dates),
            (gettext("Time"), times),
            (gettext("Timezone"), event.event_timezone),
        ]
        if event.location:
            details.append((gettext("Location"), event.location))

        subject = gettext("Booking confirmed: %(title)s") % {"title": " ".join(event.title.split())}
        message_html = sanitize_html(message)
        if strip_tags(message_html) == message_html:
            message_html = linebreaks(message_html)
        message_text = format_content(message, "plain")
        body_text = "\n".join([message_text, "", *(f"{label}: {value}" for label, value in details)])
        body_html = format_html(
            "{}<dl>{}</dl>",
            mark_safe(message_html),
            format_html_join("", "<dt>{}</dt><dd>{}</dd>", (
                (label, urlize(value)) for label, value in details
            )),
        )
        attendee = event.participants.get(email__iexact=self.email)
        stamp = event.scheduling_dtstamp.replace(microsecond=0)
        method = "REQUEST"
        payload = build_scheduling_calendar(event, method, [attendee], stamp=stamp)
        recipients = [attendee.email]
        adapter = _resolve_email_adapter_for_account(account)
        try:
            pending = False
            try:
                result = adapter.send_email(
                    to=recipients, subject=subject, body_text=body_text, body_html=body_html,
                    attachments=[
                        EmailAttachment(
                            filename="invite.ics", content=payload,
                            content_type="text/calendar", calendar_method=method,
                        )
                    ],
                )
            except EmailSendUnconfirmed as error:
                result, pending = error.result, True
                logger.warning("Unconfirmed booking email for submission %s", self.pk)
            if not pending:
                event.invitation_sent_at = stamp
                event.save(update_fields=["invitation_sent_at"])
            items = store_outbound_email(
                account=account, result=result, body_html=body_html,
                form_data={"to": recipients, "subject": subject, "body": body_text},
                pending=pending,
            )
            send_key = calendar_send_key(account, event, method, payload, recipients)
            for item in items:
                item.raw_meta_data.update(calendar_event_id=str(event.pk), calendar_send_key=send_key)
                item.save(update_fields=["raw_meta_data"])
        finally:
            close = getattr(adapter, "close", None)
            if callable(close):
                close()


OBJECT_ACTION_REGISTRY.register(
    "approve_booking",
    ObjectActionDefinition(
        models=BookingLinkSubmission,
        id="approve_booking",
        label=gettext_noop("Approve booking"),
        icon="fa-solid fa-check",
        description="Approve a pending booking and refresh its row.",
        method="POST",
        is_visible=can_show_booking_approval,
        execute=approve_booking_action,
    ),
)
