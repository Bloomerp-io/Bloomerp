export function parseWorkflowFormValue(value: string): any {
    if (/^-?\d+$/.test(value)) return parseInt(value, 10);

    const trimmed = value.trim();
    if (
        (trimmed.startsWith('{') && trimmed.endsWith('}')) ||
        (trimmed.startsWith('[') && trimmed.endsWith(']'))
    ) {
        try {
            return JSON.parse(trimmed);
        } catch {
            return value;
        }
    }

    return value;
}

/** Serialize configuration fields using the JSON outputs of compound editors. */
export function workflowFormToParameters(form: HTMLFormElement): Record<string, any> {
    const formData = new FormData(form);
    const parameters: Record<string, any> = {};
    const internalControlNames = new Set(
        Array.from(form.querySelectorAll<HTMLElement>(
            '[data-policy-editor-target] [name], [bloomerp-component="unified-filter-container"] .filter-value-editor [name], [bloomerp-component="mapping-widget"] [name]',
        ), (control) => control.getAttribute('name')),
    );
    const stringFieldNames = new Set(
        Array.from(form.querySelectorAll<HTMLElement>('[data-workflow-parameter-type="string"][name]'),
            (field) => field.getAttribute('name')),
    );
    const checkboxValues = new Map(
        Array.from(form.querySelectorAll<HTMLInputElement>('input[type="checkbox"][name]'))
            .filter((checkbox) => !internalControlNames.has(checkbox.name))
            .map((checkbox) => [checkbox.name, checkbox.checked] as const),
    );
    const multiValueFieldNames = new Set(
        Array.from(form.querySelectorAll<HTMLElement>(
            'select[multiple][name], [bloomerp-component="foreign-field-widget"][data-is-m2m="true"][data-field-name]',
        )).map((field) => field.getAttribute('name') || field.dataset.fieldName || ''),
    );

    const clearedRelations = new Set(Array.from(form.querySelectorAll<HTMLInputElement>(
        '[data-is-m2m="true"] input[data-empty-value="true"][name]',
    ), (input) => input.name));

    formData.forEach((value, key) => {
        if (key === 'csrfmiddlewaretoken' || checkboxValues.has(key) || internalControlNames.has(key)) return;
        if (value === '' && clearedRelations.has(key)) {
            parameters[key] ??= [];
            return;
        }
        const parsedValue = stringFieldNames.has(key) ? String(value) : parseWorkflowFormValue(String(value));

        if (!(key in parameters)) {
            parameters[key] = multiValueFieldNames.has(key) ? [parsedValue] : parsedValue;
            return;
        }

        const currentValue = parameters[key];
        parameters[key] = Array.isArray(currentValue)
            ? [...currentValue, parsedValue]
            : [currentValue, parsedValue];
    });

    checkboxValues.forEach((checked, name) => {
        parameters[name] = checked;
    });

    for (const widget of form.querySelectorAll<HTMLElement>('[bloomerp-component="mapping-widget"][data-mapping-name]')) {
        const name = widget.dataset.mappingName;
        if (name) parameters[name] = readTextMapping(formData, name);
    }

    return parameters;
}

/** Collect text mapping rows without overwriting duplicate keys. */
function readTextMapping(formData: FormData, name: string): Record<string, string> {
    const entries = new Map<string, string>();
    for (const index of formData.getAll(`${name}__rows`)) {
        const key = String(formData.get(`${name}__key_${index}`) ?? '');
        const value = String(formData.get(`${name}__value_${index}`) ?? '');
        if (!key && !value) continue;
        if (!key) throw new Error('Enter a key for each mapping row.');
        if (entries.has(key)) throw new Error(`The mapping key “${key}” must be unique.`);
        entries.set(key, value);
    }
    return Object.fromEntries(entries);
}
