import htmx from 'htmx.org';
import { fetchFromComponent } from './requestContext';

type ObjectPreviewTooltipOptions = {
    element: HTMLElement;
    objectId: string;
    contentTypeId: string;
};

type CleanupFn = () => void;

class ObjectPreviewTooltipManager {
    private readonly previewDelayMs = 1000;
    private tooltipEl: HTMLDivElement | null = null;
    private tooltipContentEl: HTMLDivElement | null = null;
    private showTimer: number | null = null;
    private hideTimer: number | null = null;
    private activePreviewKey: string | null = null;
    private activeAnchor: HTMLElement | null = null;
    private loadedPreviewKey: string | null = null;
    private requestToken = 0;
    private hoveredAnchor: HTMLElement | null = null;
    private isHoveringTooltip = false;

    /** Attach one anchor and release only that anchor's hover ownership during cleanup. */
    public attach({ element, objectId, contentTypeId }: ObjectPreviewTooltipOptions): CleanupFn {

        const onEnter = (): void => {
            this.hoveredAnchor = element;
            this.scheduleShow(element, objectId, contentTypeId);
        };
        const onLeave = (): void => {
            if (this.hoveredAnchor === element) {
                this.hoveredAnchor = null;
            }
            this.scheduleHide();
        };
        const onFocus = (): void => {
            this.hoveredAnchor = element;
            this.scheduleShow(element, objectId, contentTypeId);
        };
        const onBlur = (): void => {
            if (this.hoveredAnchor === element) {
                this.hoveredAnchor = null;
            }
            this.scheduleHide();
        };

        element.addEventListener("mouseenter", onEnter);
        element.addEventListener("mouseleave", onLeave);
        element.addEventListener("focus", onFocus);
        element.addEventListener("blur", onBlur);

        // Release only this anchor; another value may reference the same record.
        return (): void => {
            element.removeEventListener("mouseenter", onEnter);
            element.removeEventListener("mouseleave", onLeave);
            element.removeEventListener("focus", onFocus);
            element.removeEventListener("blur", onBlur);

            if (this.hoveredAnchor === element) {
                this.hoveredAnchor = null;
                this.scheduleHide();
            }
        };
    }

    /** Identify interactions inside the body-mounted preview, including nested icons and links. */
    public contains(target: Node): boolean {
        return !!this.tooltipEl && !this.tooltipEl.classList.contains("hidden") && this.tooltipEl.contains(target);
    }

    /** Dismiss the active preview and cancel its pending hover timers. */
    public hide(): void {
        this.clearTimers();
        this.activePreviewKey = null;
        this.activeAnchor = null;
        this.hoveredAnchor = null;
        this.isHoveringTooltip = false;
        if (this.tooltipEl) {
            this.tooltipEl.classList.add("hidden");
        }
    }

    public destroy(): void {
        this.hide();
        this.tooltipEl?.remove();
        this.tooltipEl = null;
        this.tooltipContentEl = null;
    }

    /** Scope cached actions to the request context that authorized them. */
    private getPreviewKey(anchor: HTMLElement, contentTypeId: string, objectId: string): string {
        const scope = anchor.closest<HTMLElement>('[data-request-context-id]')?.dataset.requestContextId ?? '';
        return `${contentTypeId}:${objectId}:${scope}`;
    }

    /** Reuse a visible preview while positioning it at the currently hovered value. */
    private scheduleShow(anchor: HTMLElement, objectId: string, contentTypeId: string): void {
        const previewKey = this.getPreviewKey(anchor, contentTypeId, objectId);
        const tooltipVisible = !!this.tooltipEl && !this.tooltipEl.classList.contains("hidden");
        if (this.activePreviewKey === previewKey && (this.showTimer !== null || tooltipVisible)) {
            this.activeAnchor = anchor;
            if (tooltipVisible) this.positionTooltip(anchor);
            return;
        }

        this.clearTimers();
        this.activePreviewKey = previewKey;
        this.activeAnchor = anchor;
        this.showTimer = window.setTimeout((): void => {
            this.showTimer = null;
            if (this.activeAnchor) this.show(this.activeAnchor, objectId, contentTypeId);
        }, this.previewDelayMs);
    }

    /** Load an attached anchor's preview while ignoring superseded or removed anchors. */
    private async show(anchor: HTMLElement, objectId: string, contentTypeId: string): Promise<void> {
        if (!anchor.isConnected) return;
        if (this.hideTimer) {
            window.clearTimeout(this.hideTimer);
            this.hideTimer = null;
        }

        const previewKey = this.getPreviewKey(anchor, contentTypeId, objectId);
        const tooltip = this.ensureTooltip();
        this.activePreviewKey = previewKey;
        this.activeAnchor = anchor;

        if (!tooltip.classList.contains("hidden") && this.loadedPreviewKey === previewKey) {
            this.positionTooltip(anchor);
            return;
        }

        this.setLoading();
        tooltip.classList.remove("hidden");
        this.positionTooltip(anchor);

        const requestToken = ++this.requestToken;
        const previewUrl = `/components/object-preview/${contentTypeId}/${encodeURIComponent(objectId)}/`;

        try {
            const response = await fetchFromComponent(anchor, previewUrl, {
                credentials: "same-origin",
                headers: { "X-Requested-With": "XMLHttpRequest" },
            });

            if (!response.ok) {
                throw new Error(`Preview request failed with status ${response.status}`);
            }

            const html = await response.text();
            const activeAnchor = this.activeAnchor;
            if (requestToken !== this.requestToken || this.activePreviewKey !== previewKey || !activeAnchor?.isConnected) {
                return;
            }

            if (this.tooltipContentEl) {
                this.tooltipContentEl.innerHTML = html;
                const openDetails = this.tooltipContentEl.querySelector<HTMLButtonElement>('[data-preview-open-details]');
                if (openDetails) htmx.process(openDetails);
                if (document.getElementById('main-content')) {
                    for (const link of this.tooltipContentEl.querySelectorAll<HTMLAnchorElement>('a[hx-get][hx-target="#main-content"]')) {
                        htmx.process(link);
                    }
                }
            }
            this.loadedPreviewKey = previewKey;
            this.positionTooltip(activeAnchor);
        } catch (error) {
            const activeAnchor = this.activeAnchor;
            if (requestToken !== this.requestToken || this.activePreviewKey !== previewKey || !activeAnchor?.isConnected) {
                return;
            }

            if (this.tooltipContentEl) {
                this.tooltipContentEl.innerHTML = '<div class="rounded-xl border border-gray-200 bg-white px-4 py-3 text-sm text-gray-500 shadow-xl">Preview unavailable</div>';
            }
            this.positionTooltip(activeAnchor);
            console.error("Object preview tooltip error", error);
        }
    }

    /** Create the reusable hover panel and bind its preview-only interactions once. */
    private ensureTooltip(): HTMLDivElement {
        if (this.tooltipEl && this.tooltipContentEl) {
            return this.tooltipEl;
        }

        const tooltip = document.createElement("div");
        tooltip.className = "foreign-field-preview-tooltip hidden fixed z-[120]";

        const content = document.createElement("div");
        content.className = "foreign-field-preview-tooltip-content";
        tooltip.appendChild(content);

        tooltip.addEventListener("mouseenter", () => {
            this.isHoveringTooltip = true;
            if (this.hideTimer) {
                window.clearTimeout(this.hideTimer);
                this.hideTimer = null;
            }
        });
        tooltip.addEventListener("mouseleave", () => {
            this.isHoveringTooltip = false;
            this.scheduleHide();
        });

        tooltip.addEventListener("click", this.copyValue);
        tooltip.addEventListener("htmx:beforeRequest", (): void => this.hide());

        document.body.appendChild(tooltip);
        this.tooltipEl = tooltip;
        this.tooltipContentEl = content;
        return tooltip;
    }

    /** Copy only the rendered field value and report clipboard failures without closing the preview. */
    private copyValue = async (event: MouseEvent): Promise<void> => {
        if (!(event.target instanceof Element)) return;
        const button = event.target.closest<HTMLButtonElement>("[data-preview-copy]");
        if (!button || !this.tooltipEl?.contains(button)) return;
        const field = button.closest<HTMLElement>("[data-preview-field]");
        const value = field?.querySelector<HTMLElement>("[data-preview-value]");
        const status = field?.querySelector<HTMLElement>("[data-preview-copy-status]");
        if (!value || button.disabled) return;

        event.preventDefault();
        button.disabled = true;
        if (status) status.textContent = "";
        try {
            await navigator.clipboard.writeText((value.innerText ?? value.textContent ?? "").trim());
            if (status) status.textContent = "Copied";
        } catch {
            if (status) status.textContent = "Could not copy. Select and copy the value manually.";
        } finally {
            button.disabled = false;
        }
    };

    /** Replace cached content with a spinner and invalidate the corresponding content key. */
    private setLoading(): void {
        this.loadedPreviewKey = null;
        if (!this.tooltipContentEl) return;
        this.tooltipContentEl.innerHTML = `
            <div class="w-[28rem] max-w-[min(28rem,calc(100vw-2rem))] rounded-2xl border border-gray-200 bg-white px-4 py-3 shadow-xl">
                <div class="space-y-2 animate-pulse">
                    <div class="h-4 w-2/3 rounded bg-gray-200"></div>
                    <div class="h-3 w-1/3 rounded bg-gray-100"></div>
                    <div class="mt-4 h-12 rounded bg-gray-100"></div>
                    <div class="h-12 rounded bg-gray-100"></div>
                </div>
            </div>
        `;
    }

    private positionTooltip(anchor: HTMLElement): void {
        if (!this.tooltipEl) return;

        const anchorRect = anchor.getBoundingClientRect();
        const tooltipRect = this.tooltipEl.getBoundingClientRect();
        const viewportWidth = window.innerWidth;
        const viewportHeight = window.innerHeight;

        let left = anchorRect.left + (anchorRect.width / 2) - (tooltipRect.width / 2);
        left = Math.max(12, Math.min(left, viewportWidth - tooltipRect.width - 12));

        let top = anchorRect.top - tooltipRect.height - 12;
        if (top < 12) {
            top = anchorRect.bottom + 12;
        }
        if (top + tooltipRect.height > viewportHeight - 12) {
            top = Math.max(12, viewportHeight - tooltipRect.height - 12);
        }

        this.tooltipEl.style.left = `${left}px`;
        this.tooltipEl.style.top = `${top}px`;
    }

    /** Dismiss after the hover bridge unless an anchor or the preview still owns the pointer. */
    private scheduleHide(): void {
        if (this.showTimer) {
            window.clearTimeout(this.showTimer);
            this.showTimer = null;
        }
        if (this.hideTimer) {
            window.clearTimeout(this.hideTimer);
        }
        this.hideTimer = window.setTimeout(() => {
            if (this.hoveredAnchor || this.isHoveringTooltip) {
                this.hideTimer = null;
                return;
            }
            this.hide();
        }, 150);
    }

    private clearTimers(): void {
        if (this.showTimer) {
            window.clearTimeout(this.showTimer);
            this.showTimer = null;
        }
        if (this.hideTimer) {
            window.clearTimeout(this.hideTimer);
            this.hideTimer = null;
        }
    }
}

const objectPreviewTooltipManager = new ObjectPreviewTooltipManager();

export function attachObjectPreviewTooltip(options: ObjectPreviewTooltipOptions): CleanupFn {
    return objectPreviewTooltipManager.attach(options);
}

export function hideObjectPreviewTooltip(): void {
    objectPreviewTooltipManager.hide();
}

/** Let widgets recognize preview clicks without stopping link or clipboard event propagation. */
export function isObjectPreviewTarget(target: Node): boolean {
    return objectPreviewTooltipManager.contains(target);
}
