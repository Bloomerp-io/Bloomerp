/** Identify this document across HTMX navigation, including in duplicated browser tabs. */
export const tabId = globalThis.crypto?.randomUUID?.() ?? '';

/** Attach the originating tab to requests made by HTMX. */
export function initTabHeader(): void {
    document.body.addEventListener('htmx:configRequest', (event: Event): void => {
        const { headers } = (event as CustomEvent<{ headers: Record<string, string> }>).detail;
        if (tabId) headers['X-Bloomerp-Tab-Id'] = tabId;
    });
}
