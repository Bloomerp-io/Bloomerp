import PolicyContentEditor from './components/PolicyContentEditor'
import PagesWorkspace from './components/pages/PagesWorkspace';
import Tutorial from './components/Tutorial';
import PageEditor from './components/pages/PageEditor';
import PagesPanel from './components/pages/PagesPanel';
import CalendarAvailability from "./components/inbox/CalendarAvailability";
import InboxCalendarOverlay from "./components/inbox/InboxCalendarOverlay";
import CalendarEventEditor from "./components/inbox/CalendarEventEditor";
import BookingAvailability from "./components/widgets/BookingAvailability";
import BookingLocation from "./components/widgets/BookingLocation";
import MeetingLobby from './components/communication/MeetingLobby';
import Calling from "./components/communication/Calling";
import URLWidget from "./components/widgets/URLWidget";
import Conversation from './components/communication/Conversation';
import ChatComposer from './components/ChatComposer';
import ReferenceAttachments from "./components/detail_view_components/ReferenceAttachments";
import ArtifactPicker from './components/agent/ArtifactPicker';
import ColoredChoices from './components/ColoredChoices';
import CharFieldFormatting from './components/CharFieldFormatting';
import MappingWidget from './components/MappingWidget';
import MailboxSettings from './components/widgets/MailboxSettings';
import PrepareSign from './components/document_signing/PrepareSign';
import SigningWizard from './components/document_signing/SigningWizard';
import SendSignatureRequest from './components/document_signing/SendSignatureRequest';
import StartSelfSigning from './components/document_signing/StartSelfSigning';
import SignDocument from './components/document_signing/SignDocument';
import SignaturePad from './components/document_signing/SignaturePad';
/**
 * Bloomerp Main TypeScript Entry Point
 * 
 * This file serves as the main entry point for all TypeScript modules.
 * It sets up HTMX event listeners to handle dynamically loaded content
 * and initializes modules as needed.
 */
import 'htmx.org';
import 'drawflow/dist/drawflow.min.css';

import { registerComponent, setupComponentAutoInit } from './components/BaseComponent';
import { loadFrontendExtensions } from './extensions';
import { Modal } from './components/Modal';
import { Drawer } from './components/Drawer';
import { Sidebar } from './components/sidebar/Sidebar';
import { DataTable } from './components/data_view_components/DataTable'
import { DataTableCell } from './components/data_view_components/DataTable'
import { DataViewContainer } from './components/data_view_components/DataViewContainer';
import { DataviewActionList } from './components/data_view_components/DataviewActionList';
import { DataviewCreate } from './components/data_view_components/DataviewCreate';
import { KanbanBoard } from './components/data_view_components/KanbanBoard';
import { KanbanCard } from './components/data_view_components/KanbanBoard';
import { CardView } from './components/data_view_components/CardView';
import { CardViewCard } from './components/data_view_components/CardView';
import PolicyEditorWidget from './components/widgets/PolicyEditorWidget';
import UnifiedFilterContainer from './components/filters/FilterContainer';
import RenderedFilter from './components/filters/RenderedFilter';
import PermissionCheckboxes from './components/inputs/PermissionCheckboxes';
import DropdownInput from './components/inputs/DropdownInput';
import SelectableCards from './components/inputs/SelectableCards';
import ForeignFieldWidget from './components/widgets/ForeignFieldWidget';
import ListFilterWidget from './components/widgets/ListFilterWidget';
import OneToManyFieldWidget from './components/widgets/OneToManyFieldWidget';
import CodeEditorWidget from './components/widgets/CodeEditorWidget';
import IconPickerWidget from './components/widgets/IconPickerWidget';
import AddressFieldWidget from './components/widgets/AddressFieldWidget';
import FieldSchemaEditorWidget from './components/widgets/FieldSchemaEditorWidget';
import UiMessage from './components/UiMessage';
import ObjectCRUDViewContainer from './components/detail_view_components/ObjectCRUDViewContainer';
import { DetailViewCell } from './components/detail_view_components/DetailViewCell';
import DetailTabs from './components/detail_view_components/DetailTabs';
import DetailViewFrame from './components/detail_view_components/DetailViewFrame';
import Workflow from './components/workflows/Workflow';
import GlobalSearch from './components/GlobalSearch';
import SearchSection from './components/SearchSection';
import { initTabHeader } from './utils/tabId';
import { initWorkflowApprovals } from './components/workflows/approval';
import { initMessagesWebsocket } from './modules/messages';
import WorkspaceContainer from './components/workspaces/WorkspaceContainer';
import WorkspaceTile from './components/workspaces/WorkspaceTile';
import SqlQueryEditor from './components/inputs/SqlQueryEditor';
import Canvas from './components/workspaces/tiles/Canvas';
import ForeignFieldDataViewContainer from './components/data_view_components/ForeignFieldDataViewContainer';
import { SidebarItem } from './components/sidebar/SidebarItem';
import FocusIn from './components/inputs/FocusIn';
import ShortcutTooltip from './components/ShortcutTooltip';
import DropdownKeyboard from './components/DropdownKeyboard';
import OrderedFieldSelect from './components/inputs/OrderedFieldSelect';
import BehaviorBuilder from './components/inputs/BehaviorBuilder';
import FocusOnForm from './components/FocusOnForm';
import { BloomerpTextEditor } from './components/text_editor/BloomerpTextEditor';
import { DocumentTemplateTextEditor } from './components/text_editor/DocumentTemplateTextEditor';
import { DocumentTemplateBuilder } from './components/DocumentTemplateBuilder';
import { SetupAnimationListener } from './utils/animations';
import BaseWizard from './components/BaseWizard';
import showMessage from './utils/messages';
import { setupRequestErrorToasts } from './utils/requestErrors';
import { copyToClipboard } from './utils/clipboard';
import Breadcrumb from './components/Breadcrumb';
import ResizableDiv from './components/ResizableDiv';
import { DataViewDisplayOptions } from './components/data_view_components/DisplayOptions';
import { GantChart, GantChartItem, GantChartSidebarItem } from './components/data_view_components/GantChart';
import { PivotTable } from './components/data_view_components/PivotTable';
import { Calendar, CalendarCell } from './components/data_view_components/Calendar';
import { Inbox } from './components/inbox/Inbox';
import { InboxItem } from './components/inbox/InboxItem';
import { EmailEditor } from './components/inbox/EmailEditor';
import { SelectPreference } from './components/SelectPreference';
import ThemeProvider from './components/theme/ThemeProvider';
import MarkdownCodeBlock from './components/MarkdownCodeBlock';
import { loadTranslations } from './utils/i18n';
import { setupLanguageSwitch } from './utils/languageSwitch';
import { FileBrowser } from './components/data_view_components/FileBrowser';
import ImagePreview from './components/ImagePreview';
import { initBrowserAgent } from './utils/agent';
import AgentChat from './components/agent/AgentChat';
import MessagingPanel from './components/communication/MessagingPanel';
import { setupMermaidDisplay } from './utils/mermaidDisplay';


Object.assign(window, { showMessage, copyToClipboard });
initBrowserAgent();
setupLanguageSwitch();

// Register components here
registerComponent('bloomerp:tutorial', Tutorial);
registerComponent('bloomerp:pages-workspace', PagesWorkspace);
registerComponent('bloomerp:page-editor', PageEditor);
registerComponent('bloomerp:pages-panel', PagesPanel);
registerComponent('bloomerp:prepare-sign', PrepareSign);
registerComponent('bloomerp:signing-wizard', SigningWizard);
registerComponent('bloomerp:send-signature-request', SendSignatureRequest);
registerComponent('bloomerp:start-self-signing', StartSelfSigning);
registerComponent('bloomerp:sign-document', SignDocument);
registerComponent('bloomerp:signature-pad', SignaturePad);
registerComponent('bloomerp:meeting-lobby', MeetingLobby);
registerComponent('bloomerp:artifact-picker', ArtifactPicker);
registerComponent('modal', Modal);
registerComponent('drawer', Drawer);
registerComponent('bloomerp:agent-chat', AgentChat);
registerComponent('bloomerp:messaging-panel', MessagingPanel);
registerComponent('bloomerp:im-conversation', Conversation);
registerComponent('chat-composer', ChatComposer);
registerComponent('sidebar', Sidebar);
registerComponent('breadcrumb', Breadcrumb);
registerComponent('resizable-div', ResizableDiv);
registerComponent('theme-provider', ThemeProvider);
registerComponent('markdown-code-block', MarkdownCodeBlock);
registerComponent('image-preview', ImagePreview);

// Dataview component
registerComponent('dataview-container', DataViewContainer);
registerComponent('dataview-action-list', DataviewActionList);
registerComponent('dataview-create', DataviewCreate);
registerComponent('foreign-field-dataview', ForeignFieldDataViewContainer);
registerComponent('dataview-display-options', DataViewDisplayOptions);
registerComponent('pivot-table', PivotTable);
registerComponent('calendar', Calendar);
registerComponent('calendar-cell', CalendarCell);
registerComponent('file-browser', FileBrowser)


// Datatable
registerComponent('datatable', DataTable);
registerComponent('datatable-cell', DataTableCell);


// Kanban
registerComponent('kanban-board', KanbanBoard);
registerComponent('kanban-card', KanbanCard);

// Card view
registerComponent('card-view', CardView);
registerComponent('card-view-card', CardViewCard);

// Gantt chart
registerComponent('gant-chart', GantChart);
registerComponent('gant-chart-item', GantChartItem);
registerComponent('gant-chart-sidebar-item', GantChartSidebarItem);

// Permissions table
registerComponent('policy-content-editor', PolicyContentEditor)
registerComponent('policy-editor-widget', PolicyEditorWidget)

// Filter container
registerComponent('unified-filter-container', UnifiedFilterContainer)
registerComponent('rendered-filter', RenderedFilter)

// Website builder
registerComponent('document-template-builder', DocumentTemplateBuilder)

// Permission checkboxes
registerComponent('permission-checkboxes', PermissionCheckboxes)

// Dropdown input
registerComponent('dropdown-input', DropdownInput);

// Selectable cards
registerComponent('selectable-cards', SelectableCards);

// Form widgets
registerComponent('url-widget', URLWidget);
registerComponent('foreign-field-widget', ForeignFieldWidget);
registerComponent('list-filter-widget', ListFilterWidget);
registerComponent('one-to-many-field-widget', OneToManyFieldWidget);
registerComponent('code-editor-widget', CodeEditorWidget);
registerComponent('icon-picker-widget', IconPickerWidget);
registerComponent('address-field-widget', AddressFieldWidget);
registerComponent('field-schema-editor', FieldSchemaEditorWidget);
registerComponent('bloomerp-text-editor', BloomerpTextEditor);
registerComponent('document-template-text-editor', DocumentTemplateTextEditor);


// Messages
registerComponent('ui-message', UiMessage);
setupRequestErrorToasts();

// CRUD detail/create view
registerComponent('object-crud-view-container', ObjectCRUDViewContainer);
registerComponent('detail-view-value', DetailViewCell);
registerComponent('detail-tabs', DetailTabs);
registerComponent('detail-view-frame', DetailViewFrame);

// Workflow
registerComponent('workflow', Workflow);

// Global search
registerComponent('global-search-modal', GlobalSearch);
registerComponent('search-section', SearchSection);

// Workspace components
registerComponent('workspace-container', WorkspaceContainer);
registerComponent('workspace-tile', WorkspaceTile);

registerComponent('sql-query-editor', SqlQueryEditor);

registerComponent('workspace-tile-canvas', Canvas);
registerComponent('sidebar-item', SidebarItem)
registerComponent('focus-in', FocusIn)
registerComponent('shortcut-tooltip', ShortcutTooltip);
registerComponent('dropdown-keyboard', DropdownKeyboard);
registerComponent('ordered-field-select', OrderedFieldSelect);
registerComponent('mapping-widget', MappingWidget);
registerComponent('mailbox-settings', MailboxSettings);
registerComponent('booking-availability', BookingAvailability);
registerComponent('booking-location', BookingLocation);
registerComponent('colored-choices', ColoredChoices);
registerComponent('char-field-formatting', CharFieldFormatting);
registerComponent('behavior-builder', BehaviorBuilder);

registerComponent('focus-on-form', FocusOnForm);
registerComponent('base-wizard', BaseWizard)
registerComponent('select-preference', SelectPreference)

registerComponent('inbox', Inbox)
registerComponent('inbox-item', InboxItem)

registerComponent('calendar-event-editor', CalendarEventEditor);
registerComponent('calendar-availability', CalendarAvailability);
registerComponent('inbox-calendar-overlay', InboxCalendarOverlay);
registerComponent('email-editor', EmailEditor)
registerComponent("bloomerp:calling", Calling);

SetupAnimationListener();

/** Start component scanning after translations and implementation registrations settle. */
function startApplication(): void {
    setupComponentAutoInit();
    setupMermaidDisplay();
    initTabHeader();
    initWorkflowApprovals();
    initMessagesWebsocket();
}

/** Report unavailable translations while allowing the application to start. */
function reportTranslationFailure(error: unknown): void {
    console.warn('Could not load the translation catalog', error);
}

loadTranslations()
    .catch(reportTranslationFailure)
    .then(loadFrontendExtensions)
    .finally(startApplication);

registerComponent("reference-attachments", ReferenceAttachments);
