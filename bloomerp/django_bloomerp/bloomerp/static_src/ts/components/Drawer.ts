import BaseComponent from './BaseComponent';

const OPEN_DRAWER_ATTRIBUTE = 'bloomerp-open-drawer';
const CLOSE_DRAWER_ATTRIBUTE = 'bloomerp-close-drawer';
const DRAWER_WIDTH_CLASSES = new Map([
    ['sm', 'max-w-sm'],
    ['md', 'max-w-md'],
    ['lg', 'max-w-lg'],
    ['xl', 'max-w-xl'],
    ['2xl', 'max-w-2xl'],
    ['4xl', 'max-w-4xl'],
    ['6xl', 'max-w-6xl'],
    ['full', 'max-w-full'],
]);

type DrawerSide = 'left' | 'right';

/**
 * Drawer Component
 *
 * Manages drawer behavior including:
 * - Opening/closing with animations
 * - Optional backdrop click-to-close
 * - Keyboard navigation (ESC to close)
 *
 * Usage in HTML:
 * <div bloomerp-component="drawer" id="my-drawer">
 *   <!-- drawer content -->
 * </div>
 */
export class Drawer extends BaseComponent {
    private drawerId: string = '';
    private backdropElement: HTMLElement | null = null;
    private panelElement: HTMLElement | null = null;
    private side: DrawerSide = 'right';
    private placeholder: Comment | null = null;
    private animationTimer: ReturnType<typeof setTimeout> | null = null;
    private previousBodyOverflow: string | null = null;
    private returnFocus: HTMLElement | null = null;
    private defaultTitle = '';
    private widthOverride: string | null = null;
    private bodyClassTarget: HTMLElement | null = null;
    private addedBodyClasses: string[] = [];


    private backdropClickHandler: ((e: MouseEvent) => void) | null = null;
    private escapeKeyHandler: ((e: KeyboardEvent) => void) | null = null;

    private triggerHandlers: Array<{ element: EventTarget; handler: EventListener }> = [];

    /** Bind drawer controls and release them when its owning view is replaced. */
    public initialize(): void {
        if (!this.element) {
            console.warn('Drawer component: element is null');
            return;
        }

        this.drawerId = this.element.id;
        if (!this.drawerId) {
            console.warn('Drawer component requires an id attribute', this.element);
            return;
        }

        this.element.addEventListener('htmx:beforeCleanupElement', this.onCleanup);
        this.syncElements();

        if (!this.panelElement) {
            console.warn(`Drawer structure not found for ID: ${this.drawerId}`, {
                backdrop: this.backdropElement,
                panel: this.panelElement,
            });
            return;
        }

        this.defaultTitle = this.panelElement.querySelector('[data-drawer-title]')?.textContent ?? '';
        this.setupBackdropClickHandler();
        this.setupEscapeKeyHandler();
        this.setupTriggerButtons();
        document.body.addEventListener('bloomerp:close-drawer', this.onCloseRequest);
    }

    public onAfterSwap(): void {
        this.setupTriggerButtons();
    }

    private syncElements(): void {
        if (!this.element) return;

        this.backdropElement = this.element;
        this.panelElement = this.backdropElement.querySelector(
            `#${this.drawerId}-panel`
        ) as HTMLElement | null;

        if (!this.panelElement) {
            this.panelElement = this.backdropElement.querySelector(
                '[data-drawer-panel]'
            ) as HTMLElement | null;
        }

        const sideAttribute = this.element.getAttribute('data-side');
        this.side = sideAttribute === 'left' ? 'left' : 'right';
    }

    /** Handle drawer triggers, including buttons inserted by later HTMX swaps. */
    private setupTriggerButtons(): void {
        if (!this.element) return;

        this.clearTriggerHandlers();

        const drawer = this;
        /** Route clicks from a trigger or its children to this drawer instance. */
        function handleDrawerTrigger(event: Event): void {
            if (!(event.target instanceof Element)) return;
            const trigger = event.target.closest(
                `[${OPEN_DRAWER_ATTRIBUTE}], [${CLOSE_DRAWER_ATTRIBUTE}]`
            );
            if (trigger?.getAttribute(OPEN_DRAWER_ATTRIBUTE) === drawer.drawerId) {
                drawer.applyTriggerPresentation(trigger);
                drawer.open(undefined, trigger.getAttribute('bloomerp-set-drawer-body-class-to') ?? '');
            } else if (trigger?.getAttribute(CLOSE_DRAWER_ATTRIBUTE) === drawer.drawerId) {
                drawer.close();
            }
        }
        document.addEventListener('click', handleDrawerTrigger);
        this.triggerHandlers.push({ element: document, handler: handleDrawerTrigger });
    }

    /** Apply action presentation or restore the drawer defaults for a plain opener. */
    private applyTriggerPresentation(trigger: Element): void {
        if (!this.panelElement) return;

        const hasOverrides = trigger.getAttribute('bloomerp-set-drawer-title-for') === this.drawerId;
        const heading = this.panelElement.querySelector<HTMLElement>('[data-drawer-title]');
        if (heading) {
            const title = (hasOverrides && trigger.getAttribute('bloomerp-set-drawer-title-to')) || this.defaultTitle;
            heading.textContent = title;
            heading.hidden = !title;
        }

        const size = hasOverrides ? trigger.getAttribute('bloomerp-set-drawer-size-to') : null;
        const width = size ? DRAWER_WIDTH_CLASSES.get(size) ?? null : null;
        if (width === this.widthOverride && (!width || this.panelElement.classList.contains(width))) return;

        const defaultWidth = DRAWER_WIDTH_CLASSES.get(this.element.dataset.drawerSize ?? '') ?? 'max-w-md';
        this.panelElement.classList.remove(defaultWidth, this.widthOverride ?? defaultWidth);
        this.panelElement.classList.add(width ?? defaultWidth);
        this.widthOverride = width;
    }

    /** Replace opener-supplied classes while preserving the declared body classes. */
    private applyBodyClass(bodyClass: string): void {
        this.bodyClassTarget?.classList.remove(...this.addedBodyClasses);
        const body = document.getElementById(`${this.drawerId}-body`);
        this.bodyClassTarget = null;
        this.addedBodyClasses = [];
        if (!body || !this.panelElement?.contains(body)) return;
        this.bodyClassTarget = body;
        this.addedBodyClasses = (bodyClass.match(/\S+/g) ?? []).filter(
            (name: string): boolean => !body.classList.contains(name),
        );
        body.classList.add(...this.addedBodyClasses);
    }

    private clearTriggerHandlers(): void {
        this.triggerHandlers.forEach(({ element, handler }) => {
            element.removeEventListener('click', handler);
        });
        this.triggerHandlers = [];
    }

    private setupBackdropClickHandler(): void {
        if (!this.backdropElement) return;

        const backdropClickClose = this.element?.getAttribute(
            'data-backdrop-click-close'
        );
        const shouldClose = backdropClickClose !== 'false';

        if (shouldClose) {
            this.backdropClickHandler = (e: MouseEvent) => {
                if (e.target === this.backdropElement) {
                    this.close();
                }
            };
            this.backdropElement.addEventListener('click', this.backdropClickHandler);
        }
    }

    private setupEscapeKeyHandler(): void {
        this.escapeKeyHandler = (e: KeyboardEvent) => {
            if (e.key !== 'Escape') return;

            const openDrawers = document.querySelectorAll(
                '[bloomerp-component="drawer"]:not(.hidden)'
            ) as NodeListOf<HTMLElement>;
            if (openDrawers.length === 0) return;

            const lastDrawer = openDrawers[openDrawers.length - 1];
            if (lastDrawer.id === this.drawerId) {
                this.close();
            }
        };

        document.addEventListener('keydown', this.escapeKeyHandler);
    }

    /** Close the drawer named by a successful form submission. */
    private readonly onCloseRequest = (event: Event): void => {
        const detail = (event as CustomEvent<{ drawerId?: string }>).detail;
        if (detail?.drawerId === this.drawerId) this.close();
    };

    private getClosedTranslateClass(): string {
        return this.side === 'left' ? '-translate-x-full' : 'translate-x-full';
    }

    /** Open with optional body classes and remember the originating control for focus restoration. */
    public open(returnFocus?: HTMLElement, bodyClass: string = ''): void {
        if (!this.element) return;
        this.syncElements();

        if (!this.backdropElement || !this.panelElement) {
            console.warn(`Drawer elements not found for ID: ${this.drawerId}`);
            return;
        }

        this.applyBodyClass(bodyClass);
        const wasHidden = this.backdropElement.classList.contains('hidden');
        if (wasHidden) {
            this.returnFocus = returnFocus ?? (document.activeElement instanceof HTMLElement ? document.activeElement : null);
        }
        if (this.animationTimer) clearTimeout(this.animationTimer);
        // Escape the main content's stacking context so the backdrop covers navigation.
        if (this.element.dataset.portalToBody === 'true' && !this.placeholder && this.element.parentElement !== document.body) {
            this.placeholder = document.createComment('drawer');
            this.element.before(this.placeholder);
            this.placeholder.parentElement?.addEventListener('htmx:beforeCleanupElement', this.onCleanup);
            document.body.appendChild(this.element);
        }
        if (this.element.dataset.lockScroll !== 'false') {
            this.previousBodyOverflow ??= document.body.style.overflow;
            document.body.style.overflow = 'hidden';
        }
        this.backdropElement.classList.remove('hidden');
        this.backdropElement.classList.add('flex');
        if (wasHidden && !returnFocus && this.element.hasAttribute('data-drawer-focus-panel')) {
            this.panelElement.tabIndex = -1;
            this.panelElement.focus({ preventScroll: true });
        }

        const closedClass = this.getClosedTranslateClass();
        this.panelElement.classList.remove('translate-x-0');
        this.panelElement.classList.add(closedClass);

        this.animationTimer = setTimeout(() => {
            this.panelElement?.classList.remove(closedClass);
            this.panelElement?.classList.add('translate-x-0');
        }, 10);

    }

    /** Close the panel and return keyboard focus to its connected originating control. */
    public close(): void {
        this.syncElements();

        if (!this.backdropElement || !this.panelElement) {
            console.warn(`Drawer elements not found for ID: ${this.drawerId}`);
            return;
        }

        if (this.animationTimer) clearTimeout(this.animationTimer);
        const closedClass = this.getClosedTranslateClass();
        this.panelElement.classList.remove('translate-x-0');
        this.panelElement.classList.add(closedClass);

        this.animationTimer = setTimeout(() => {
            this.backdropElement?.classList.remove('flex');
            this.backdropElement?.classList.add('hidden');
            this.restorePosition();
            if (this.returnFocus?.isConnected) this.returnFocus.focus({ preventScroll: true });
            this.returnFocus = null;
        }, 200);
    }

    /** Return a portaled drawer to its owner and restore the prior scrolling state. */
    private restorePosition(): void {
        if (this.placeholder) {
            this.placeholder.parentElement?.removeEventListener('htmx:beforeCleanupElement', this.onCleanup);
            if (this.placeholder.isConnected) this.placeholder.replaceWith(this.element);
            else this.element.remove();
            this.placeholder = null;
        }
        if (this.previousBodyOverflow !== null) {
            document.body.style.overflow = this.previousBodyOverflow;
            this.previousBodyOverflow = null;
        }
    }

    /** Release the drawer when HTMX removes it or the view owning its portal. */
    private onCleanup = (event: Event): void => {
        if (event.target === this.element || event.target === this.placeholder?.parentElement) this.destroy();
    };

    /** Release timers, global controls, and any portal created by this drawer. */
    public override destroy(): void {
        this.returnFocus = null;
        document.body.removeEventListener('bloomerp:close-drawer', this.onCloseRequest);
        this.element?.removeEventListener('htmx:beforeCleanupElement', this.onCleanup);
        if (this.animationTimer) clearTimeout(this.animationTimer);
        this.backdropElement?.classList.remove('flex');
        this.backdropElement?.classList.add('hidden');
        this.restorePosition();
        if (this.backdropElement && this.backdropClickHandler) {
            this.backdropElement.removeEventListener('click', this.backdropClickHandler);
        }

        if (this.escapeKeyHandler) {
            document.removeEventListener('keydown', this.escapeKeyHandler);
        }

        this.clearTriggerHandlers();
        super.destroy();
    }
}
