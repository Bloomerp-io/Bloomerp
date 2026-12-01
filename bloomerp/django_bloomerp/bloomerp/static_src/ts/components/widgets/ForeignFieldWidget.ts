import { fetchFromComponent } from "../../utils/requestContext";
import { t as _ } from "@/utils/i18n";
import { getItemNavigationKey } from "@/utils/itemNavigation";
import renderDataview from "@/utils/dataview";
import { createModalInstance } from "@/utils/modals";
import { t } from "@/utils/i18n";
import { parseInitialFilters } from "@/components/filters/definition";
import { Modal } from "../Modal";
import type { ForeignFieldSelection } from "@/components/data_view_components/ForeignFieldDataViewContainer";
import htmx from "htmx.org";
import { attachObjectPreviewTooltip, hideObjectPreviewTooltip, isObjectPreviewTarget } from "@/utils/objectPreviewTooltip";
import { BaseWidget, type BaseWidgetSerializableState } from "./BaseWidget";

type ForeignFieldWidgetSerializableState = BaseWidgetSerializableState & {
    inputValue: string;
    selections: Array<{ id: string; label: string; url: string }>;
};

export default class ForeignFieldWidget extends BaseWidget {
    private readonly maxVisibleSelections = 4;
    private readonly createSuccessEventName = 'bloomerp:foreign-field-object-created';
    private readonly advancedSelectionEventName = 'bloomerp:foreign-field-dataview-select';
    private input: HTMLInputElement | null = null;
    private dropdown: HTMLElement | null = null;
    private resultsList: HTMLUListElement | null = null;
    private selectedContainer: HTMLElement | null = null;
    private debounceTimer: number | null = null;
    private isM2M: boolean = false;
    private contentTypeId: string | null = null;
    private fieldName: string | null = null;
    private isDisabled: boolean = false;
    private outsideClickHandler: (e: MouseEvent) => void;
    private boundOnInput: any = null;
    private boundOnResultClick: any = null;
    private boundCreateClick: any = null;
    private boundAdvancedClick: any = null;
    private boundOnKeyDown: any = null;
    private boundOnDropdownKeyDown: any = null;
    private currentIndex: number = -1;
    private boundOnFocus: any = null;
    private boundOnFocusOut: any = null;
    private previewCleanupFns: Array<() => void> = [];
    private widgetInstanceId: string = '';
    private createSuccessHandler: ((event: Event) => void) | null = null;
    private createModal: Modal | null = null;
    private advancedModal: Modal | null = null;
    private advancedSelectionHandler: ((event: Event) => void) | null = null;
    private advancedSelectionTarget: HTMLElement | null = null;
    private advancedModalClosedHandler: (() => void) | null = null;
    private advancedModalClosedTarget: HTMLElement | null = null;
    private originalDropdownParent: HTMLElement | null = null;
    private originalDropdownNextSibling: ChildNode | null = null;
    private dropdownPopoverHost: HTMLElement | null = null;
    /** Close nested results before their top-layer parent disappears. */
    private onPopoverToggle = (event: Event): void => {
        if ((event as ToggleEvent).newState === 'closed') this.hideDropdown();
    };
    private repositionDropdownHandler: (() => void) | null = null;
    private searchAbortController: AbortController | null = null;
    private searchRequestId: number = 0;
    private selectionAbortController: AbortController | null = null;
    private selectionRequestId: number = 0;

    private createControlEl: HTMLElement | null = null;
    private advancedControlEl: HTMLElement | null = null;
    

    /** Connect the input, result menu, and related-object controls. */
    public initialize(): void {
        this.outsideClickHandler = this.handleOutsideClick.bind(this);

        this.input = this.element.querySelector('input[type="text"]') as HTMLInputElement;
        this.dropdown = this.element.querySelector('.foreign-field-dropdown') as HTMLElement;
        this.resultsList = this.element.querySelector('.foreign-field-results') as HTMLUListElement;
        this.selectedContainer = this.element.querySelector('.foreign-field-selected') as HTMLElement;

        this.isM2M = this.element.dataset.isM2m === 'true';
        this.contentTypeId = this.element.dataset.contentTypeId || null;
        this.fieldName = this.element.dataset.fieldName || null;
        this.isDisabled = this.element.dataset.disabled === 'true';
        this.widgetInstanceId = this.ensureWidgetInstanceId();

        if (!this.input || !this.dropdown || !this.resultsList || !this.selectedContainer || !this.fieldName || !this.contentTypeId) {
            return;
        }

        this.applyInitialSelections();

        this.boundOnInput = this.onInput.bind(this);
        this.boundOnResultClick = this.onResultClick.bind(this);
        this.boundOnFocus = this.onFocus.bind(this);
        this.boundOnFocusOut = this.onFocusOut.bind(this);
        this.boundOnKeyDown = this.onKeyDown.bind(this);
        this.boundOnDropdownKeyDown = this.onDropdownKeyDown.bind(this);
        this.input.addEventListener('input', this.boundOnInput);
        this.input.addEventListener('focus', this.boundOnFocus);
        this.input.addEventListener('keydown', this.boundOnKeyDown);
        this.element.addEventListener('focusout', this.boundOnFocusOut);
        this.resultsList.addEventListener('click', this.boundOnResultClick);
        this.dropdown.addEventListener('keydown', this.boundOnDropdownKeyDown);
        this.dropdown.addEventListener('focusout', this.boundOnFocusOut);

        // wire create / advanced controls inside dropdown (if present)
        this.createControlEl = this.element.querySelector('.foreign-field-dropdown [data-action="create-new"]') as HTMLElement | null;
        this.advancedControlEl = this.element.querySelector('.foreign-field-dropdown [data-action="advanced-query"]') as HTMLElement | null;

        // Add event listeners for create and advanced controls
        if (this.createControlEl) {
            this.boundCreateClick = (e: Event) => this.handleCreateClick(e);
            this.createControlEl.addEventListener('click', this.boundCreateClick);
        }
        if (this.advancedControlEl) {
            this.boundAdvancedClick = (e: Event) => this.handleAdvancedClick(e);
            this.advancedControlEl.addEventListener('click', this.boundAdvancedClick);
        }
        document.addEventListener('click', this.outsideClickHandler);
    }

    /** Release widget listeners and any dialogs owned by this field. */
    public destroy(): void {
        if (this.input && this.boundOnInput) this.input.removeEventListener('input', this.boundOnInput);
        if (this.input && this.boundOnFocus) this.input.removeEventListener('focus', this.boundOnFocus);
        if (this.input && this.boundOnKeyDown) this.input.removeEventListener('keydown', this.boundOnKeyDown);
        if (this.resultsList && this.boundOnResultClick) this.resultsList.removeEventListener('click', this.boundOnResultClick);
        if (this.dropdown && this.boundOnFocusOut) this.dropdown.removeEventListener('focusout', this.boundOnFocusOut);
        if (this.dropdown && this.boundOnDropdownKeyDown) this.dropdown.removeEventListener('keydown', this.boundOnDropdownKeyDown);
        if (this.createControlEl && this.boundCreateClick) this.createControlEl.removeEventListener('click', this.boundCreateClick);
        if (this.advancedControlEl && this.boundAdvancedClick) this.advancedControlEl.removeEventListener('click', this.boundAdvancedClick);
        if (this.boundOnFocusOut) this.element.removeEventListener('focusout', this.boundOnFocusOut);
        document.removeEventListener('click', this.outsideClickHandler);
        this.cancelPendingSearch();
        this.selectionAbortController?.abort();
        this.cleanupPreviewHandlers();
        this.teardownCreateSuccessListener();
        this.teardownAdvancedSelectionListener();
        this.createModal?.destroy();
        this.advancedModal?.destroy();
        this.createModal = null;
        this.advancedModal = null;
        this.restoreDropdown();
    }

    private onFocus(e: Event) {
        if (!this.input) return;
        const q = this.input.value.trim();
        // Fetch initial results (empty query will return first 10)
        this.fetchResults(q);
    }

    private onFocusOut(e: FocusEvent): void {
        const nextTarget = e.relatedTarget as HTMLElement | null;
        if (nextTarget && (this.element.contains(nextTarget) || this.dropdown?.contains(nextTarget))) return;
        this.hideDropdown();
    }

    private applyInitialSelections(): void {
        const ids = this.parseDataArray(this.element.dataset.selectedIds);
        if (!ids.length) return;

        const labels = this.parseDataArray(this.element.dataset.selectedLabels);
        const urls = this.parseDataArray(this.element.dataset.selectedUrls);
        const labelFallback = (index: number) => labels[index] ?? ids[index] ?? '';
        const urlFallback = (index: number) => urls[index] ?? '';

        if (this.isM2M) {
            ids.forEach((id, index) => {
                if (!id) return;
                this.selectObject(id, labelFallback(index), urlFallback(index), false);
            });
        } else {
            this.selectObject(ids[0], labelFallback(0), urlFallback(0), false);
        }
    }

    private parseDataArray(value?: string): string[] {
        if (!value) return [];
        try {
            const parsed = JSON.parse(value);
            if (Array.isArray(parsed)) {
                return parsed
                    .map((item) => String(item).trim())
                    .filter((item) => item.length > 0);
            }
        } catch {
            // fall back to CSV parsing
        }
        return value
            .split(',')
            .map((item) => item.trim())
            .filter((item) => item.length > 0);
    }

    /** Load a new object form into a private dialog while preserving parent forms. */
    private handleCreateClick(e: Event): void {
        e.preventDefault();
        this.hideDropdown();
        if (!this.contentTypeId || this.createModal?.element.isConnected) return;
        const modal = createModalInstance('create-object-modal', this.input || this.element);
        this.createModal = modal;
        modal.element.addEventListener('bloomerp:modal-closed', this.handleCreateModalClosed, { once: true });
        this.setupCreateSuccessListener(modal);
        const body = modal.getBodyElement();
        body.textContent = t('Loading…');
        modal.open();
        void htmx.ajax('get', `/components/create-object/${this.contentTypeId}/?foreign_field_widget_id=${encodeURIComponent(this.widgetInstanceId)}`, {
            source: body,
            target: body,
            swap: 'innerHTML',
        }).catch((error: unknown): void => {
            if (body.isConnected) body.textContent = t('Unable to load this form. Close the dialog and try again.');
            console.error('Failed to load create object modal:', error);
        });
    }

    /** Release the creation subscription when the user cancels or completes a dialog. */
    private handleCreateModalClosed = (): void => {
        this.teardownCreateSuccessListener();
        this.createModal = null;
    };

    /** Open an instance-local advanced selector, including inside a create dialog. */
    private async handleAdvancedClick(e: Event): Promise<void> {
        e.preventDefault();
        this.hideDropdown();
        if (!this.contentTypeId || this.advancedModal?.element.isConnected) return;
        const modal = createModalInstance('advanced-query-modal', this.input || this.element);
        this.advancedModal = modal;

        modal.setSize('full');
        modal.open();
        this.setupAdvancedSelectionListener(modal);

        // 2. Populate the modal with the 
        // 3. Render the data view into the modal body and wait for the container instance
        try {
            await renderDataview(
                modal.getBodyElement(),
                Number(this.contentTypeId),
                'foreign-field-dataview',
                this.element.dataset.choicesFilter
                    ? parseInitialFilters(this.element.dataset.choicesFilter)
                    : undefined,
            );
        } catch (err) {
            // handle render/init errors gracefully
            console.error('Error rendering data view:', err);
        }

    }

    /** Edit selected tokens without leaving the searchable relationship control. */
    private onKeyDown(e: KeyboardEvent): void {
        if (this.isDisabled || e.isComposing) return;
        if ((e.key === 'Backspace' || e.key === 'Delete') && this.input?.value === '') {
            const selection = this.getSelections().at(-1);
            if (selection) {
                e.preventDefault();
                this.removeSelection(selection.id);
                return;
            }
        }
        if (!this.dropdown || this.dropdown.classList.contains('hidden')) return;
        const items = this.getSelectableItems();
        if (!items.length) return;

        if (e.key === 'ArrowDown') {
            e.preventDefault();
            this.currentIndex = (this.currentIndex + 1) % items.length;
            this.highlightItem(items, this.currentIndex);
        } else if (e.key === 'ArrowUp') {
            e.preventDefault();
            this.currentIndex = (this.currentIndex - 1 + items.length) % items.length;
            this.highlightItem(items, this.currentIndex);
        } else if (e.key === 'Enter') {
            e.preventDefault();
            const item = this.currentIndex >= 0
                ? items[this.currentIndex]
                : items.find((candidate: HTMLElement): boolean => Boolean(candidate.dataset.id));
            item?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
        } else if (e.key === 'Escape') {
            e.preventDefault();
            this.hideDropdown();
        } else if (e.key === 'Tab' && !e.shiftKey) {
            e.preventDefault();
            this.currentIndex = 0;
            this.highlightItem(items, this.currentIndex);
            items[this.currentIndex]?.focus();
        }
    }

    /** Keep nested result navigation and dismissal separate from the owning filter. */
    private onDropdownKeyDown(e: KeyboardEvent): void {
        if (e.key === 'Escape' && this.dropdown && !this.dropdown.classList.contains('hidden')) {
            e.preventDefault();
            e.stopPropagation();
            this.input?.focus();
            this.hideDropdown();
            return;
        }
        if (this.dropdownPopoverHost && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
            e.stopPropagation();
        }
        // Dropdowns can be portalled to body, outside their layout container.
        if (getItemNavigationKey(e)) {
            const forwarded = new KeyboardEvent('keydown', {
                key: e.key, ctrlKey: e.ctrlKey, altKey: e.altKey,
                shiftKey: e.shiftKey, metaKey: e.metaKey, bubbles: true, cancelable: true,
            });
            this.element.dispatchEvent(forwarded);
            if (forwarded.defaultPrevented) {
                e.preventDefault();
                e.stopPropagation();
                this.hideDropdown();
            }
            return;
        }
        if (e.key !== 'Tab' || !this.dropdown || this.dropdown.classList.contains('hidden')) return;

        const items = this.getSelectableItems();
        const currentItem = (e.target as HTMLElement).closest<HTMLElement>('li, [data-action]');
        const currentItemIndex = currentItem ? items.indexOf(currentItem) : -1;
        if (currentItemIndex < 0) return;

        e.preventDefault();
        if (e.shiftKey) {
            if (currentItemIndex === 0) {
                this.input?.focus();
                return;
            }
            items[currentItemIndex - 1]?.focus();
            return;
        }

        if (currentItemIndex < items.length - 1) {
            items[currentItemIndex + 1]?.focus();
            return;
        }

        this.hideDropdown();
        this.focusNextElementAfterInput();
    }

    private getSelectableItems(): HTMLElement[] {
        const arr: HTMLElement[] = [];
        if (this.resultsList) {
            const lis = Array.from(this.resultsList.querySelectorAll('li')) as HTMLElement[];
            for (const li of lis) arr.push(li);
        }
        if (this.createControlEl) arr.push(this.createControlEl);
        if (this.advancedControlEl) arr.push(this.advancedControlEl);
        return arr;
    }

    private highlightItem(items: HTMLElement[], index: number) {
        // remove existing highlights
        items.forEach((it) => it.classList.remove('bg-gray-100'));
        const el = items[index];
        if (!el) return;
        el.classList.add('bg-gray-100');
        // ensure visible
        if (typeof (el as any).scrollIntoView === 'function') {
            (el as HTMLElement).scrollIntoView({ block: 'nearest' });
        }
    }

    /** Recognize widget interactions even after a portalled result is removed during selection. */
    public ownsEvent(event: Event): boolean {
        const path = event.composedPath();
        return path.includes(this.element) || (this.dropdown !== null && path.includes(this.dropdown));
    }

    /** Keep portalled previews interactive while preserving ordinary outside-click dismissal. */
    private handleOutsideClick(e: MouseEvent): void {
        const target = e.target as Node;
        if (isObjectPreviewTarget(target)) return;
        if (!this.element.contains(target) && !this.dropdown?.contains(target)) {
            this.hideDropdown();
            this.closeOverflowMenus();
            hideObjectPreviewTooltip();
        }
    }

    private onInput(): void {
        if (!this.input) return;
        const q = this.input.value.trim();
        this.cancelPendingSearch();
        this.debounceTimer = window.setTimeout(() => {
            this.debounceTimer = null;
            if (q.length === 0) {
                this.clearResults();
                return;
            }
            this.fetchResults(q);
        }, 250);
    }

    /** Search authorized objects within the source field's allowed choices. */
    private async fetchResults(query: string): Promise<void> {
        if (!this.contentTypeId) return;
        const requestId = ++this.searchRequestId;
        this.searchAbortController?.abort();
        const abortController = new AbortController();
        this.searchAbortController = abortController;
        const params = new URLSearchParams({ fk_search_results_query: query });
        if (this.element.dataset.choicesFilter) {
            params.set('filter', this.element.dataset.choicesFilter);
        }
        const url = `/components/search-objects/${this.contentTypeId}/?${params}`;
        try {
            const resp = await fetchFromComponent(this.element, url, {
                credentials: 'same-origin',
                signal: abortController.signal,
            });
            if (!resp.ok || requestId !== this.searchRequestId) return;
            const data = await resp.json();
            if (requestId !== this.searchRequestId) return;
            this.renderResults(data.objects || []);
        } catch (err) {
            if (abortController.signal.aborted) return;
            console.error('ForeignFieldWidget fetch error', err);
        } finally {
            if (this.searchAbortController === abortController) {
                this.searchAbortController = null;
            }
        }
    }

    /** Render localized search feedback while preserving related object names. */
    private renderResults(objects: Array<{id:number, string_representation:string, detail_url?: string}>): void {
        if (!this.resultsList || !this.dropdown) return;
        this.resultsList.innerHTML = '';
        this.currentIndex = -1;
        if (!objects.length) {
            const li = document.createElement('li');
            li.textContent = _('No results');
            li.className = 'px-3 py-2 text-sm text-gray-500';
            li.tabIndex = 0;
            this.resultsList.appendChild(li);
            this.showDropdown();
            return;
        }

        for (const obj of objects) {
            const li = document.createElement('li');
            li.dataset.id = String(obj.id);
            li.dataset.label = obj.string_representation;
            li.dataset.url = obj.detail_url || '';
            li.className = 'px-3 py-2 hover:bg-gray-100 cursor-pointer text-sm';
            li.textContent = obj.string_representation;
            li.tabIndex = 0;
            this.resultsList.appendChild(li);
        }
        this.showDropdown();
    }

    /** Select a search result while retaining the input cursor. */
    private onResultClick(e: Event): void {
        const target = e.target as HTMLElement;
        const li = target.closest('li');
        if (!li || !li.dataset.id) return;
        const id = li.dataset.id;
        const label = li.dataset.label || li.textContent || id;
        const url = li.dataset.url || '';
        this.selectObject(id, label, url);
        this.clearResults();
    }

    /** Select an object and replace any control representing an explicitly cleared value. */
    private selectObject(id: string, label: string, url: string = '', emitChange: boolean = true): void {
        if (!this.fieldName || !this.selectedContainer || (emitChange && this.isDisabled)) return;

        const previousValue = this.getValue();
        this.removeEmptyValueInputs();

        if (this.isM2M) {
            // prevent duplicates
            if (this.getSelectionInputs().some((input) => input.value === id)) {
                if (this.input) this.input.value = '';
                this.hideDropdown();
                if (emitChange && document.activeElement !== this.input) {
                    this.input?.focus({ preventScroll: true });
                    this.hideDropdown();
                }
                return;
            }
            const hidden = document.createElement('input');
            hidden.type = 'hidden';
            hidden.name = this.fieldName;
            hidden.value = id;
            hidden.dataset.generated = 'true';
            hidden.dataset.label = label;
            hidden.dataset.url = url;
            hidden.disabled = this.isDisabled;
            this.element.appendChild(hidden);
            if (this.input) this.input.value = '';
        } else {
            // single value: remove previous generated hidden inputs
            this.getSelectionInputs().forEach((input) => input.remove());
            const hidden = document.createElement('input');
            hidden.type = 'hidden';
            hidden.name = this.fieldName;
            hidden.value = id;
            hidden.dataset.generated = 'true';
            hidden.dataset.label = label;
            hidden.dataset.url = url;
            hidden.disabled = this.isDisabled;
            this.element.appendChild(hidden);
            if (this.input) this.input.value = '';
        }

        this.renderSelectedState();
        this.hideDropdown();
        if (emitChange && document.activeElement !== this.input) {
            this.input?.focus({ preventScroll: true });
            this.hideDropdown();
        }

        if (emitChange && !this.valuesEqual(previousValue, this.getValue())) {
            this.onChange();
        }
    }


    /** Render a selected object as primary-colored plain text with a remove control. */
    private createBadge(id: string, label: string, url: string = ''): HTMLElement {
        const badge = document.createElement('span');
        badge.className = 'foreign-field-badge inline-flex items-center gap-1 text-sm text-primary mr-1';
        badge.dataset.id = id;

        const content = document.createElement(url ? 'a' : 'span');
        content.className = url
            ? 'max-w-56 truncate focus:outline-none focus:underline'
            : 'max-w-56 truncate';
        content.textContent = label;
        this.attachPreview(content, id);
        if (url) {
            content.setAttribute('href', url);
        }
        badge.appendChild(content);

        if (this.isDisabled) {
            badge.setAttribute('aria-disabled', 'true');
            badge.classList.add('opacity-60');
        } else {
            const removeButton = document.createElement('button');
            removeButton.type = 'button';
            removeButton.className = 'px-1 leading-none hover:text-primary focus:outline-none focus:text-primary';
            removeButton.setAttribute('aria-label', _('Remove {label}').replace('{label}', label));
            removeButton.textContent = '×';
            /** Remove this token without navigating its preview link. */
            removeButton.addEventListener('click', (ev: MouseEvent): void => {
                ev.preventDefault();
                ev.stopPropagation();
                this.removeSelection(id);
            });
            badge.appendChild(removeButton);
        }
        return badge;
    }

    /** Remove one selected token and keep the control ready for further editing. */
    private removeSelection(id: string): void {
        if (this.isDisabled) return;
        if (!this.fieldName) return;
        const previousValue = this.getValue();
        // remove hidden input(s)
        const inputs = this.getSelectionInputs();
        for (const inp of inputs) {
            if (inp.value === id) inp.remove();
        }
        // Keep a named empty control so partial forms can distinguish a cleared
        // relation from a field that was not included in the submission.
        this.ensureEmptyValueInput();

        // if single select, clear visible input
        if (!this.isM2M) {
            if (this.input) this.input.value = '';
        }
        this.renderSelectedState();
        this.input?.focus({ preventScroll: true });
        this.hideDropdown();

        if (!this.valuesEqual(previousValue, this.getValue())) {
            this.onChange();
        }
    }

    /** Submit an explicit empty value only after the final selected token is removed. */
    private ensureEmptyValueInput(): void {
        if (!this.fieldName || this.getSelectionInputs().length) return;
        if (this.element.querySelector(`input[type=hidden][name="${this.fieldName}"][data-empty-value="true"]`)) {
            return;
        }

        const emptyValueInput = document.createElement('input');
        emptyValueInput.type = 'hidden';
        emptyValueInput.name = this.fieldName;
        emptyValueInput.value = '';
        emptyValueInput.dataset.emptyValue = 'true';
        this.element.appendChild(emptyValueInput);
    }

    /** Remove empty-value controls before submitting a new relation selection. */
    private removeEmptyValueInputs(): void {
        if (!this.fieldName) return;
        this.element
            .querySelectorAll(
                `input[type=hidden][name="${this.fieldName}"][data-empty-value="true"]`,
            )
            .forEach((input) => input.remove());
    }

    private getSelectionInputs(): HTMLInputElement[] {
        if (!this.fieldName) return [];
        return Array.from(
            this.element.querySelectorAll(`input[type=hidden][name="${this.fieldName}"][data-generated="true"]`)
        ) as HTMLInputElement[];
    }

    private getSelections(): Array<{ id: string; label: string; url: string }> {
        return this.getSelectionInputs()
            .filter((input) => input.value.trim().length > 0)
            .map((input) => ({
                id: input.value,
                label: input.dataset.label || input.value,
                url: input.dataset.url || '',
            }));
    }

    /** Render selected records and activate their detail links inside the application shell. */
    private renderSelectedState(): void {
        if (!this.selectedContainer) return;

        this.cleanupPreviewHandlers();
        hideObjectPreviewTooltip();
        this.selectedContainer.innerHTML = '';

        const selections = this.getSelections();
        if (!selections.length) {
            return;
        }

        const visibleSelections = selections.slice(0, this.maxVisibleSelections);
        const overflowSelections = selections.slice(this.maxVisibleSelections);

        for (const selection of visibleSelections) {
            this.selectedContainer.appendChild(this.createBadge(selection.id, selection.label, selection.url));
        }

        if (overflowSelections.length) {
            this.selectedContainer.appendChild(this.createOverflowMenu(overflowSelections));
        }
        if (document.getElementById('main-content')) {
            for (const link of this.selectedContainer.querySelectorAll<HTMLAnchorElement>('a[href]')) {
                if (link.origin !== location.origin) continue;
                link.setAttribute('hx-boost', 'true');
                link.setAttribute('hx-target', '#main-content');
                link.setAttribute('hx-swap', 'innerHTML');
                link.setAttribute('hx-push-url', 'true');
                htmx.process(link);
            }
        }
    }

    private createOverflowMenu(selections: Array<{ id: string; label: string; url: string }>): HTMLElement {
        const wrapper = document.createElement('div');
        wrapper.className = 'foreign-field-overflow relative inline-block align-top';

        const toggle = document.createElement('button');
        toggle.type = 'button';
        toggle.className = 'foreign-field-overflow-toggle inline-flex items-center rounded-full border border-gray-300 bg-white px-3 py-1 text-xs font-medium text-gray-700 hover:bg-gray-50';
        toggle.textContent = '...';
        toggle.setAttribute('aria-label', `Show ${selections.length} more selected values`);
        if (this.isDisabled) {
            toggle.disabled = true;
        }

        const menu = document.createElement('div');
        menu.className = 'foreign-field-overflow-menu hidden absolute left-0 top-full z-50 mt-2 min-w-72 rounded-xl border border-gray-200 bg-white p-2 shadow-lg';

        selections.forEach((selection) => {
            menu.appendChild(this.createOverflowItem(selection.id, selection.label, selection.url));
        });

        toggle.addEventListener('click', (event) => {
            event.preventDefault();
            event.stopPropagation();
            const isOpen = !menu.classList.contains('hidden');
            this.closeOverflowMenus();
            if (!isOpen) {
                menu.classList.remove('hidden');
            }
        });

        wrapper.appendChild(toggle);
        wrapper.appendChild(menu);
        return wrapper;
    }

    private createOverflowItem(id: string, label: string, url: string): HTMLElement {
        const row = document.createElement('div');
        row.className = 'flex items-center justify-between gap-3 rounded-xl px-3 py-2 text-sm hover:bg-gray-50';

        const labelEl = document.createElement(url ? 'a' : 'span');
        labelEl.className = 'min-w-0 flex-1 truncate text-gray-700';
        labelEl.textContent = label;
        if (url) {
            labelEl.setAttribute('href', url);
            labelEl.classList.add('hover:underline');
            this.attachPreview(labelEl, id);
        }
        row.appendChild(labelEl);

        if (!this.isDisabled) {
            const deleteButton = document.createElement('button');
            deleteButton.type = 'button';
            deleteButton.className = 'shrink-0 rounded-md px-2 py-1 text-xs font-medium text-red-600 hover:bg-red-50';
            deleteButton.textContent = 'Delete';
            deleteButton.addEventListener('click', (event) => {
                event.preventDefault();
                event.stopPropagation();
                this.removeSelection(id);
            });
            row.appendChild(deleteButton);
        }

        return row;
    }

    private closeOverflowMenus(): void {
        const menus = this.element.querySelectorAll('.foreign-field-overflow-menu');
        menus.forEach((menu) => menu.classList.add('hidden'));
    }

    private ensureWidgetInstanceId(): string {
        if (this.element.dataset.widgetInstanceId) {
            return this.element.dataset.widgetInstanceId;
        }

        const widgetId = `foreign-field-widget-${Math.random().toString(36).slice(2, 11)}`;
        this.element.dataset.widgetInstanceId = widgetId;
        return widgetId;
    }

    private setupCreateSuccessListener(modal: Modal): void {
        this.teardownCreateSuccessListener();
        this.createSuccessHandler = (event: Event) => {
            const detail = (event as CustomEvent).detail || {};
            if (detail.foreign_field_widget_id !== this.widgetInstanceId) return;
            if (String(detail.content_type_id || '') !== String(this.contentTypeId || '')) return;
            if (!detail.object_id) return;

            this.selectObject(
                String(detail.object_id),
                String(detail.object_label || detail.object_id),
                String(detail.object_detail_url || ''),
            );
            modal.close();
            this.teardownCreateSuccessListener();
        };
        document.body.addEventListener(this.createSuccessEventName, this.createSuccessHandler);
    }

    private teardownCreateSuccessListener(): void {
        if (!this.createSuccessHandler) return;
        document.body.removeEventListener(this.createSuccessEventName, this.createSuccessHandler);
        this.createSuccessHandler = null;
    }

    /** Route selections and cancellation from this widget's own advanced dialog. */
    private setupAdvancedSelectionListener(modal: Modal): void {
        this.teardownAdvancedSelectionListener();
        this.advancedSelectionTarget = modal.getBodyElement();
        this.advancedModalClosedTarget = modal.element;
        this.advancedSelectionHandler = (event: Event): void => {
            const selection = (event as CustomEvent<ForeignFieldSelection>).detail;
            if (!selection?.objectId) return;

            this.selectObject(
                String(selection.objectId),
                String(selection.objectString || selection.objectId),
                selection.detailUrl || '',
            );
            if (!this.isM2M) {
                modal.close();
                this.teardownAdvancedSelectionListener();
            }
        };
        this.advancedModalClosedHandler = (): void => {
            this.teardownAdvancedSelectionListener();
            this.advancedModal = null;
        };
        this.advancedSelectionTarget.addEventListener(
            this.advancedSelectionEventName,
            this.advancedSelectionHandler,
        );
        this.advancedModalClosedTarget?.addEventListener(
            'bloomerp:modal-closed',
            this.advancedModalClosedHandler,
            { once: true },
        );
    }

    private teardownAdvancedSelectionListener(): void {
        if (this.advancedSelectionTarget && this.advancedSelectionHandler) {
            this.advancedSelectionTarget.removeEventListener(
                this.advancedSelectionEventName,
                this.advancedSelectionHandler,
            );
        }
        if (this.advancedModalClosedTarget && this.advancedModalClosedHandler) {
            this.advancedModalClosedTarget.removeEventListener(
                'bloomerp:modal-closed',
                this.advancedModalClosedHandler,
            );
        }
        this.advancedSelectionTarget = null;
        this.advancedSelectionHandler = null;
        this.advancedModalClosedTarget = null;
        this.advancedModalClosedHandler = null;
    }

    private attachPreview(element: HTMLElement, objectId: string): void {
        if (!this.contentTypeId) return;
        this.previewCleanupFns.push(
            attachObjectPreviewTooltip({
                element,
                objectId,
                contentTypeId: this.contentTypeId,
            })
        );
    }

    private cleanupPreviewHandlers(): void {
        this.previewCleanupFns.forEach((cleanup) => cleanup());
        this.previewCleanupFns = [];
    }

    public getValue(): string | string[] {
        const values = this.getSelectionInputs().map((input) => input.value);
        return this.isM2M ? values : (values[0] || '');
    }

    /** Restore string or numeric relation identifiers while retaining existing labels. */
    public setValue(value: unknown, emitChange: boolean = false): void {
        const previousValue = this.getValue();
        const nextValues = Array.isArray(value)
            ? value.map((item: unknown): string => String(item))
            : ((typeof value === "string" && value !== "") || (typeof value === "number" && Number.isFinite(value))
                ? [String(value)] : []);
        const existingSelections = this.getSelections();
        this.selectionAbortController?.abort();
        const selectionRequestId = ++this.selectionRequestId;

        this.getSelectionInputs().forEach((input) => input.remove());

        if (!this.fieldName) {
            return;
        }

        if (nextValues.length) {
            this.removeEmptyValueInputs();
        }

        nextValues.forEach((id) => {
            const existingSelection = existingSelections.find((selection) => selection.id === id);
            const hidden = document.createElement("input");
            hidden.type = "hidden";
            hidden.name = this.fieldName;
            hidden.value = id;
            hidden.dataset.generated = "true";
            hidden.dataset.label = existingSelection?.label || id;
            hidden.dataset.url = existingSelection?.url || "";
            hidden.disabled = this.isDisabled;
            this.element.appendChild(hidden);
        });

        if (this.input) {
            this.input.value = "";
        }

        this.renderSelectedState();
        this.hideDropdown();

        const unresolvedIds = nextValues.filter((id: string): boolean =>
            !existingSelections.some((selection): boolean => selection.id === id && selection.label !== id),
        );
        if (unresolvedIds.length) void this.resolveSelections(unresolvedIds, selectionRequestId);

        if (emitChange && !this.valuesEqual(previousValue, this.getValue())) {
            this.onChange();
        }
    }

    /** Resolve programmatically selected IDs to labels through the authorized object search. */
    private async resolveSelections(ids: string[], requestId: number): Promise<void> {
        if (!this.contentTypeId) return;
        const controller = new AbortController();
        this.selectionAbortController = controller;
        const params = new URLSearchParams();
        if (this.element.dataset.choicesFilter) {
            params.set('filter', this.element.dataset.choicesFilter);
        }
        ids.forEach((id: string): void => { params.append('fk_selected_id', id); });
        const url = `/components/search-objects/${this.contentTypeId}/?${params}`;
        try {
            const response = await fetchFromComponent(this.element, url, {
                credentials: 'same-origin',
                signal: controller.signal,
            });
            if (!response.ok || requestId !== this.selectionRequestId || !this.element.isConnected) return;
            const data: { objects?: Array<{ id: string; string_representation: string; detail_url?: string }> } = await response.json();
            if (requestId !== this.selectionRequestId || !this.element.isConnected) return;
            for (const object of data.objects ?? []) {
                const selection = this.getSelectionInputs().find((input: HTMLInputElement): boolean => input.value === String(object.id));
                if (!selection) continue;
                selection.dataset.label = object.string_representation;
                selection.dataset.url = object.detail_url ?? '';
            }
            this.renderSelectedState();
        } catch (error) {
            if (!controller.signal.aborted) console.error('ForeignFieldWidget selection lookup error', error);
        } finally {
            if (this.selectionAbortController === controller) this.selectionAbortController = null;
        }
    }

    public override getSerializableState(): ForeignFieldWidgetSerializableState {
        return {
            value: this.getValue(),
            inputValue: this.input?.value || "",
            selections: this.getSelections().map((selection) => ({ ...selection })),
        };
    }

    /** Restore selections from serialized widget state without retaining an empty sentinel. */
    public override setSerializableState(state: BaseWidgetSerializableState, emitChange: boolean = false): void {
        this.selectionAbortController?.abort();
        this.selectionRequestId += 1;
        const previousValue = this.getValue();
        const nextState = state as ForeignFieldWidgetSerializableState;
        const nextSelections = Array.isArray(nextState.selections) ? nextState.selections : [];

        this.getSelectionInputs().forEach((input) => input.remove());

        if (!this.fieldName) {
            return;
        }

        if (nextSelections.length) {
            this.removeEmptyValueInputs();
        }

        nextSelections.forEach((selection) => {
            const hidden = document.createElement("input");
            hidden.type = "hidden";
            hidden.name = this.fieldName;
            hidden.value = selection.id;
            hidden.dataset.generated = "true";
            hidden.dataset.label = selection.label;
            hidden.dataset.url = selection.url;
            hidden.disabled = this.isDisabled;
            this.element.appendChild(hidden);
        });

        if (this.input) {
            this.input.value = nextState.inputValue || "";
        }

        this.renderSelectedState();
        this.hideDropdown();

        if (emitChange && !this.valuesEqual(previousValue, this.getValue())) {
            this.onChange();
        }
    }

    private clearResults() {
        if (this.resultsList) this.resultsList.innerHTML = '';
        this.hideDropdown();
    }

    /** Display results in the same rendering layer as their input. */
    private showDropdown(): void {
        if (!this.dropdown) return;

        this.portalDropdown();
        this.dropdown.classList.remove('hidden');
        this.positionDropdown();
    }

    /** Cancel pending searches and return hidden results to the widget. */
    private hideDropdown(): void {
        if (!this.dropdown) return;

        this.cancelPendingSearch();
        this.dropdown.classList.add('hidden');
        this.restoreDropdown();
    }

    private cancelPendingSearch(): void {
        if (this.debounceTimer !== null) {
            window.clearTimeout(this.debounceTimer);
            this.debounceTimer = null;
        }
        this.searchRequestId += 1;
        this.searchAbortController?.abort();
        this.searchAbortController = null;
    }

    private focusNextElementAfterInput(): void {
        if (!this.input) return;

        const focusScope = this.element.closest<HTMLElement>('[bloomerp-component="modal"]') || document.body;
        const focusableElements = Array.from(focusScope.querySelectorAll<HTMLElement>(
            'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'
        )).filter((element) => {
            if (element.hasAttribute('disabled')) return false;
            if (element.closest('.hidden')) return false;
            return element.getClientRects().length > 0;
        });
        const inputIndex = focusableElements.indexOf(this.input);
        if (inputIndex < 0) return;

        const nextElement = focusableElements[inputIndex + 1];
        if (nextElement) {
            nextElement.focus();
        } else if (focusScope !== document.body) {
            focusableElements[0]?.focus();
        }
    }

    /** Preserve top-layer ancestry without changing ordinary body-portalled widgets. */
    private portalDropdown(): void {
        if (!this.dropdown || this.originalDropdownParent) return;
        const popover = this.element.closest<HTMLElement>('[popover]');
        this.dropdownPopoverHost = popover?.matches(':popover-open') ? popover : null;

        this.originalDropdownParent = this.dropdown.parentElement;
        this.originalDropdownNextSibling = this.dropdown.nextSibling;
        (this.dropdownPopoverHost ?? document.body).appendChild(this.dropdown);
        this.dropdownPopoverHost?.addEventListener('beforetoggle', this.onPopoverToggle);

        this.dropdown.style.position = 'absolute';
        this.dropdown.style.right = 'auto';
        this.dropdown.style.marginTop = '0';
        this.dropdown.style.zIndex = '9999';

        /** Keep the results attached to the control as its visible area changes. */
        this.repositionDropdownHandler = (): void => this.positionDropdown();
        window.addEventListener('resize', this.repositionDropdownHandler);
        this.dropdownPopoverHost?.addEventListener('transitionend', this.repositionDropdownHandler);
        window.addEventListener('scroll', this.repositionDropdownHandler, true);
        window.visualViewport?.addEventListener('resize', this.repositionDropdownHandler);
        window.visualViewport?.addEventListener('scroll', this.repositionDropdownHandler);
    }

    /** Remove portal listeners and restore the original parent, order, and styles. */
    private restoreDropdown(): void {
        if (!this.dropdown || !this.originalDropdownParent) return;

        const originalParent = this.originalDropdownParent;
        const originalNextSibling = this.originalDropdownNextSibling;
        const popoverHost = this.dropdownPopoverHost;
        const repositionHandler = this.repositionDropdownHandler;
        // Moving a focused result can synchronously fire focusout, which calls
        // hideDropdown again. Invalidate restoration before any DOM mutation so
        // that nested cleanup cannot move the same node a second time.
        this.originalDropdownParent = null;
        this.originalDropdownNextSibling = null;
        this.dropdownPopoverHost = null;
        this.repositionDropdownHandler = null;

        popoverHost?.removeEventListener('beforetoggle', this.onPopoverToggle);
        if (repositionHandler) {
            popoverHost?.removeEventListener('transitionend', repositionHandler);
            window.removeEventListener('resize', repositionHandler);
            window.removeEventListener('scroll', repositionHandler, true);
            window.visualViewport?.removeEventListener('resize', repositionHandler);
            window.visualViewport?.removeEventListener('scroll', repositionHandler);
        }

        this.dropdown.style.position = '';
        this.dropdown.style.left = '';
        this.dropdown.style.right = '';
        this.dropdown.style.top = '';
        this.dropdown.style.width = '';
        this.dropdown.style.maxHeight = '';
        this.dropdown.style.overflowY = '';
        this.dropdown.style.marginTop = '';
        this.dropdown.style.zIndex = '';

        if (
            originalNextSibling
            && originalNextSibling.parentNode === originalParent
        ) {
            originalParent.insertBefore(this.dropdown, originalNextSibling);
        } else {
            originalParent.appendChild(this.dropdown);
        }
    }

    /** Fit the results above or below the control while preserving portal coordinates. */
    private positionDropdown(): void {
        if (!this.dropdown || !this.input || this.dropdown.classList.contains('hidden')) return;

        const control = this.element.querySelector<HTMLElement>('.foreign-field-control') || this.input;
        const inputRect = control.getBoundingClientRect();
        const host = this.dropdownPopoverHost;
        const hostRect = host?.getBoundingClientRect();
        const scaleX = host?.offsetWidth && hostRect ? hostRect.width / host.offsetWidth || 1 : 1;
        const scaleY = host?.offsetHeight && hostRect ? hostRect.height / host.offsetHeight || 1 : 1;
        this.dropdown.style.width = `${Math.max(inputRect.width / scaleX, 160)}px`;

        const gap = 4;
        const viewport = window.visualViewport;
        const viewportTop = viewport?.offsetTop ?? 0;
        const viewportBottom = viewportTop + (viewport?.height ?? window.innerHeight);
        const above = Math.max(0, inputRect.top - viewportTop - 2 * gap);
        const below = Math.max(0, viewportBottom - inputRect.bottom - 2 * gap);
        const height = this.dropdown.scrollHeight * scaleY;
        const openAbove = height > below && above > below;
        const available = openAbove ? above : below;
        const needsScroll = height > available;
        this.dropdown.style.maxHeight = needsScroll ? `${available / scaleY}px` : '';
        this.dropdown.style.overflowY = needsScroll ? 'auto' : '';

        const top = openAbove ? inputRect.top - gap - Math.min(height, available) : inputRect.bottom + gap;
        const left = host && hostRect
            ? (inputRect.left - hostRect.left) / scaleX - host.clientLeft + host.scrollLeft
            : inputRect.left + window.scrollX;
        const portalTop = host && hostRect
            ? (top - hostRect.top) / scaleY - host.clientTop + host.scrollTop
            : top + window.scrollY;
        this.dropdown.style.left = `${left}px`;
        this.dropdown.style.top = `${portalTop}px`;
    }

    private valuesEqual(left: string | string[], right: string | string[]): boolean {
        if (Array.isArray(left) || Array.isArray(right)) {
            if (!Array.isArray(left) || !Array.isArray(right)) {
                return false;
            }

            if (left.length !== right.length) {
                return false;
            }

            return left.every((value, index) => value === right[index]);
        }

        return left === right;
    }
}
