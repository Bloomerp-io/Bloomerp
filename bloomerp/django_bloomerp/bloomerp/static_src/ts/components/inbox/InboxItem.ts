import htmx from "htmx.org";
import BaseComponent from "../BaseComponent";
import { insertSkeleton } from "@/utils/animations";

export class InboxItem extends BaseComponent {
    private renderTarget: HTMLElement | null = null;
    private clickHandler: ((event: Event) => void) | null = null;
    private actionClickHandler: ((event: Event) => void) | null = null;

    /** Attach preview activation or detail actions according to the rendered mode. */
    public initialize(): void {
        if (!this.element) return;

        if (this.isDetailMode()) {
            this.setupCloseListener();
            return;
        }

        this.renderTarget = this.getRenderTarget();
        this.clickHandler = (event: Event): void => {
            event.preventDefault();
            this.render();
        };
        this.element.addEventListener('click', this.clickHandler);
    }

    public destroy(): void {
        if (this.element && this.clickHandler) {
            this.element.removeEventListener('click', this.clickHandler);
        }
        if (this.element && this.actionClickHandler) {
            this.element.removeEventListener('click', this.actionClickHandler);
        }
        this.renderTarget = null;
        this.clickHandler = null;
        this.actionClickHandler = null;
    }

    /** Reveal the detail panel and load this message into its preview target. */
    public render(): void {
        if (!this.element) return;

        const url = this.getRenderUrl();
        const target = this.renderTarget || this.getRenderTarget();
        if (!url || !target) return;

        const panel = target.closest<HTMLElement>('[bloomerp-component="resizable-div"]');
        if (panel) panel.hidden = false;
        insertSkeleton(target);

        htmx.ajax('get', url, { target });
    }

    private getRenderUrl(): string | null {
        const itemId = this.getDataAttribute('inboxItemId');
        const inbox = this.getInboxElement();
        const urlTemplate = inbox?.dataset.renderInboxItemUrl || null;
        if (!itemId || !urlTemplate) return null;

        return urlTemplate.replace('REPLACE_WITH_ID', itemId);
    }

    private getRenderTarget(): HTMLElement | null {
        const inbox = this.getInboxElement();
        const targetSelector = inbox?.dataset.renderInboxItemTarget || null;
        if (!targetSelector) return null;

        return document.querySelector(targetSelector);
    }

    /** Delegate the close button within the message detail. */
    private setupCloseListener(): void {
        if (!this.element) return;

        this.actionClickHandler = (event: Event): void => {
            const close = (event.target as HTMLElement | null)?.closest('[data-inbox-close]');
            if (close && this.element?.contains(close)) {
                event.preventDefault();
                event.stopPropagation();
                this.closeDetail();
            }
        };

        this.element.addEventListener('click', this.actionClickHandler);
    }

    /** Clear and hide the preview, returning keyboard focus to the message in the list. */
    private closeDetail(): void {
        const target = this.getRenderTarget();
        if (!target) return;
        const itemId = this.getDataAttribute('inboxItemId');
        const row = document.getElementById(`inbox-item-${itemId}`)?.querySelector<HTMLElement>('[data-inbox-row-button]');
        const panel = target.closest<HTMLElement>('[bloomerp-component="resizable-div"]');
        htmx.swap(target, '', { swapStyle: 'innerHTML', swapDelay: 0, settleDelay: 0 });
        if (panel) panel.hidden = true;
        row?.focus();
    }

    private getInboxElement(): HTMLElement | null {
        if (!this.element) return null;
        return this.element.closest<HTMLElement>('[bloomerp-component="inbox"]');
    }

    private isDetailMode(): boolean {
        return this.getDataAttribute('inboxItemDetail') === 'true';
    }
}
