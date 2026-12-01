import { MessageType } from '../components/UiMessage';
import { t } from './i18n';
import showMessage from './messages';

/** Translate and display the shared HTTP 500 toast. */
function showServerErrorToast(): void {
    showMessage(t('Something went wrong on the server. Please try again.'), MessageType.ERROR);
}

/** Schedule toast rendering separately from the request's response handling. */
function notifyRequestStatus(status: number): void {
    if (status === 500) window.queueMicrotask(showServerErrorToast);
}

/** Inspect the completed HTMX request even if its initiating element has been removed. */
function onHtmxRequestFinished(event: Event): void {
    notifyRequestStatus((event.currentTarget as XMLHttpRequest).status);
}

/** Observe the request directly so its completion does not depend on DOM event bubbling. */
function watchHtmxRequest(event: Event): void {
    const detail = (event as CustomEvent<{ xhr?: XMLHttpRequest }>).detail;
    detail?.xhr?.addEventListener('loadend', onHtmxRequestFinished, { once: true });
}

/** Install the shared HTTP 500 feedback for HTMX and browser fetch calls. */
export function setupRequestErrorToasts(): void {
    document.addEventListener('htmx:beforeSend', watchHtmxRequest, { capture: true });
    document.addEventListener('htmx:historyCacheMiss', watchHtmxRequest, { capture: true });

    const originalFetch = window.fetch.bind(window);
    /** Forward fetch options and return the original response with its body intact. */
    window.fetch = async function fetchWithErrorToast(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
        const response = await originalFetch(input, init);
        notifyRequestStatus(response.status);
        return response;
    };
}
