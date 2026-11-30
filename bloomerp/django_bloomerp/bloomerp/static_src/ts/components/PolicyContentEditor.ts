import htmx from "htmx.org";

import BaseComponent, { getComponent } from "./BaseComponent";
import { BaseWidget } from "./widgets/BaseWidget";
import type ForeignFieldWidget from "./widgets/ForeignFieldWidget";
import type PolicyEditorWidget from "./widgets/PolicyEditorWidget";
import { t } from "../utils/i18n";
import { fetchFromComponent } from "../utils/requestContext";

/** Load the policy editor for the content type selected in the model form. */
export default class PolicyContentEditor extends BaseComponent {
    private scope: ForeignFieldWidget | null = null;
    private value: HTMLInputElement | null = null;
    private target: HTMLElement | null = null;
    private message: HTMLElement | null = null;
    private editor: PolicyEditorWidget | null = null;
    private pending: AbortController | null = null;
    /** Reset grants after the selected model changes. */
    private readonly changeScope = (): void => this.reload(true);
    /** Dispose of the editor when its form fragment is replaced. */
    private readonly onCleanup = (event: Event): void => {
        if (event.target === this.element) this.destroy();
    };

    /** Watch the regular form's content type and render the initial editor. */
    public initialize(): void {
        const element = this.element;
        const field = element?.dataset.contentTypeField;
        if (!element || !field) return;
        const scope = element.closest("form")?.querySelector<HTMLElement>(
            `[bloomerp-component="foreign-field-widget"][data-field-name="${CSS.escape(field)}"]`,
        );
        if (!scope) return;
        this.scope = getComponent(scope) as ForeignFieldWidget | null;
        this.value = this.element?.querySelector<HTMLInputElement>("[data-policy-content]") ?? null;
        this.target = this.element?.querySelector<HTMLElement>("[data-policy-editor-target]") ?? null;
        this.message = this.element?.querySelector<HTMLElement>("[data-policy-editor-message]") ?? null;
        if (!this.scope || !this.value || this.value.disabled) return;

        scope.addEventListener(BaseWidget.changeEventName, this.changeScope);
        element.addEventListener("htmx:beforeCleanupElement", this.onCleanup);
        this.reload(false);
    }

    /** Stop observing the form and discard its pending fragment request. */
    public override destroy(): void {
        this.scope?.element?.removeEventListener(BaseWidget.changeEventName, this.changeScope);
        this.element?.removeEventListener("htmx:beforeCleanupElement", this.onCleanup);
        this.pending?.abort();
        this.editor?.destroy();
        this.editor = null;
        super.destroy();
    }

    /** Clear grants when a different model is selected and request its editor. */
    private reload(scopeChanged: boolean): void {
        this.pending?.abort();
        this.editor?.destroy();
        this.editor = null;
        const scope = this.scope?.getValue();
        const endpoint = this.element?.dataset.editorUrl;
        if (!this.target || !this.value || !this.message || !endpoint) return;
        this.target.replaceChildren();
        if (scopeChanged) {
            this.value.value = "{}";
            this.value.dispatchEvent(new Event("input", { bubbles: true }));
        }

        if (typeof scope !== "string" || !scope) {
            this.message.textContent = t("Choose a content type to configure permissions.");
            return;
        }
        this.message.textContent = t("Loading permissions…");
        const pending = new AbortController();
        this.pending = pending;
        const url = new URL(endpoint, window.location.origin);
        url.searchParams.set("content_type", scope);
        void this.load(url, this.target, this.message, pending.signal);
    }

    /** Install the current request's editor fragment and initialize its controls. */
    private async load(url: URL, target: HTMLElement, message: HTMLElement, signal: AbortSignal): Promise<void> {
        try {
            const response = await fetchFromComponent(this.element, url, { signal });
            if (!response.ok) throw new Error(t("Unable to load permissions."));
            const html = await response.text();
            if (signal.aborted) return;
            target.innerHTML = html;
            htmx.process(target);
            const root = target.querySelector<HTMLElement>('[bloomerp-component="policy-editor-widget"]');
            this.editor = root ? getComponent(root) as PolicyEditorWidget | null : null;
            message.textContent = "";
        } catch {
            if (!signal.aborted) message.textContent = t("Unable to load permissions.");
        }
    }
}
