import assert from 'node:assert/strict';
import test from 'node:test';

import { JSDOM } from 'jsdom';

import { workflowFormToParameters } from './formParameters.ts';

interface TestControl {
    name: string;
    type?: string;
    value: string;
    checked?: boolean;
    multiple?: boolean;
    policyControl?: boolean;
    filterControl?: boolean;
    stringParameter?: boolean;
}

class TestFormData {
    private entries: Array<[string, string]>;

    constructor(form: HTMLFormElement) {
        const controls = (form as HTMLFormElement & { testControls: TestControl[] }).testControls;
        this.entries = controls
            .filter((control) => control.type !== 'checkbox' || control.checked)
            .map((control) => [control.name, control.value]);
    }

    forEach(callback: (value: string, key: string) => void): void {
        this.entries.forEach(([key, value]) => callback(value, key));
    }
}

/** Provide the named control groups read by the workflow form serializer. */
function createForm(controls: TestControl[]): HTMLFormElement {
    return {
        testControls: controls,
        /** Return the fixture controls matched by a serializer query. */
        querySelectorAll(selector: string): unknown[] {
            if (selector === 'input[type="checkbox"][name]') {
                return controls.filter((control) => control.type === 'checkbox');
            }
            const matches = selector.includes('[data-policy-editor-target]')
                ? controls.filter((control) => control.policyControl || control.filterControl)
                : selector.includes('[data-workflow-parameter-type=')
                    ? controls.filter((control) => control.stringParameter)
                    : controls.filter((control) => control.multiple);
            return matches.map((control) => ({
                getAttribute: (name: string) => name === 'name' ? control.name : null,
                dataset: {},
            }));
        },
    } as unknown as HTMLFormElement;
}

test('serializes named checkboxes as booleans, including unchecked checkboxes', () => {
    const originalFormData = globalThis.FormData;
    globalThis.FormData = TestFormData as unknown as typeof FormData;

    try {
        const form = createForm([
            { name: 'continue_on_empty', type: 'checkbox', value: 'on', checked: false },
            { name: 'include_archived', type: 'checkbox', value: 'on', checked: true },
        ]);

        assert.deepEqual(workflowFormToParameters(form), {
            continue_on_empty: false,
            include_archived: true,
        });
    } finally {
        globalThis.FormData = originalFormData;
    }
});

/** Persist the policy document without its internal permissions controls. */
function checkPolicyFieldSerialization(): void {
    const originalFormData = globalThis.FormData;
    globalThis.FormData = TestFormData as unknown as typeof FormData;

    try {
        const policy = { global_permissions: ['view_todo'], access_rules: [] };
        const form = createForm([
            { name: 'content_type_id', value: '12' },
            { name: 'required_policy', value: JSON.stringify(policy) },
            { name: 'policy-editor-global-12', type: 'checkbox', value: 'view_todo', checked: true, policyControl: true },
        ]);
        assert.deepEqual(workflowFormToParameters(form), { content_type_id: 12, required_policy: policy });
    } finally {
        globalThis.FormData = originalFormData;
    }
}

test('stores the required policy as one workflow parameter', checkPolicyFieldSerialization);

/** Persist the action label and grouped filters using only their configured values. */
function checkObjectActionSerialization(): void {
    const originalFormData = globalThis.FormData;
    globalThis.FormData = TestFormData as unknown as typeof FormData;

    try {
        const filters = [{ connector: 'AND', conditions: [{ field_path: 'title', lookup_id: 'equals', value: 'Review' }] }];
        const form = createForm([
            { name: 'label', value: '123', stringParameter: true },
            { name: 'filters', value: JSON.stringify(filters) },
            { name: 'value', value: 'Review', filterControl: true },
        ]);
        assert.deepEqual(workflowFormToParameters(form), { label: '123', filters });
    } finally {
        globalThis.FormData = originalFormData;
    }
}

test('stores the action label as text and filters as grouped JSON', checkObjectActionSerialization);

test('preserves non-checkbox parsing, multi-values, and CSRF exclusion', () => {
    const originalFormData = globalThis.FormData;
    globalThis.FormData = TestFormData as unknown as typeof FormData;

    try {
        const form = createForm([
            { name: 'csrfmiddlewaretoken', value: 'token' },
            { name: 'limit', value: '12' },
            { name: 'filters', value: '{"active":true}' },
            { name: 'tags', value: 'one', multiple: true },
            { name: 'tags', value: 'two', multiple: true },
        ]);

        assert.deepEqual(workflowFormToParameters(form), {
            limit: 12,
            filters: { active: true },
            tags: ['one', 'two'],
        });
    } finally {
        globalThis.FormData = originalFormData;
    }
});

/** Preserve mapping text and reject duplicate keys before converting rows to an object. */
function checkMappingSerialization(): void {
    const dom = new JSDOM(`<form>
        <textarea name="criteria" data-workflow-parameter-type="string">123</textarea>
        <div bloomerp-component="mapping-widget" data-mapping-name="choices">
            <input type="hidden" name="choices__present" value="1">
            <input type="hidden" name="choices__rows" value="2">
            <input name="choices__key_2" value="Billing-v2">
            <textarea name="choices__value_2">123</textarea>
            <input type="hidden" name="choices__rows" value="5">
            <input name="choices__key_5" value="support_team">
            <textarea name="choices__value_5">  Technical support  </textarea>
            <input type="hidden" name="choices__rows" value="6">
            <input name="choices__key_6">
            <textarea name="choices__value_6"></textarea>
            <template><input name="choices__key___prefix__"></template>
        </div>
    </form>`);
    const originalFormData = globalThis.FormData;
    globalThis.FormData = dom.window.FormData as typeof FormData;
    try {
        const form = dom.window.document.querySelector('form')!;
        assert.deepEqual(workflowFormToParameters(form), {
            criteria: '123',
            choices: { 'Billing-v2': '123', support_team: '  Technical support  ' },
        });
        const key = form.querySelector<HTMLInputElement>('[name="choices__key_5"]')!;
        key.value = 'Billing-v2';
        assert.throws(() => workflowFormToParameters(form), /must be unique/);
        key.value = 'Key with spaces';
        assert.equal(workflowFormToParameters(form).choices['Key with spaces'], '  Technical support  ');
    } finally {
        globalThis.FormData = originalFormData;
        dom.window.close();
    }
}

test('stores mapping rows as a single parameter and rejects duplicate keys', checkMappingSerialization);
