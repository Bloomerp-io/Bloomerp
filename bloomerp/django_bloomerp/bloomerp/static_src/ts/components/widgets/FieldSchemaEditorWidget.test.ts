import assert from 'node:assert/strict';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { JSDOM, type DOMWindow } from 'jsdom';
import { build } from 'vite';
import type FieldSchemaEditorWidget from './FieldSchemaEditorWidget.ts';

const result = await build({
    configFile: false,
    logLevel: 'silent',
    build: {
        write: false,
        lib: {
            entry: fileURLToPath(new URL('./FieldSchemaEditorWidget.ts', import.meta.url)),
            formats: ['iife'],
            name: 'FieldSchemaEditor',
        },
    },
});
const bundle = Array.isArray(result) ? result[0] : result;
assert('output' in bundle);
const script = bundle.output[0];
assert(script.type === 'chunk');

interface FixtureWindow extends DOMWindow {
    FieldSchemaEditor: typeof FieldSchemaEditorWidget;
}

/** Drive the editor through native form controls and restore the submitted JSON. */
test('edits construction settings and submits the arranged schema as one JSON value', function (): void {
    const dom = new JSDOM(`<!doctype html><form>
        <div data-choose="Select an option" data-yes="Yes" data-no="No"
             data-invalid-list="Enter a JSON array" data-required-list="Add an item">
            <input type="hidden" name="schema" data-schema-value>
            <p data-schema-error hidden></p>
            <div data-schema-rows></div>
            <button type="button" data-schema-add>Add</button>
            <template data-schema-row>
                <div>
                    <input data-schema-name required>
                    <select data-schema-type required></select>
                    <details data-schema-options-panel><div data-schema-options></div></details>
                    <button type="button" data-schema-up>Up</button>
                    <button type="button" data-schema-down>Down</button>
                    <button type="button" data-schema-remove>Remove</button>
                </div>
            </template>
        </div>
    </form>`, { runScripts: 'outside-only', url: 'https://app.example/' });
    const w = dom.window as FixtureWindow;
    const form = w.document.querySelector('form')!;
    const root = form.firstElementChild as HTMLElement;
    const input = root.querySelector<HTMLInputElement>('[data-schema-value]')!;
    root.dataset.schemaCatalog = JSON.stringify({
        types: [{
            id: 'ForeignKey',
            label: 'Foreign Key',
            defaults: { on_delete: 'CASCADE' },
            options: [
                { id: 'to', label: 'Related Model', kind: 'model', required: true, mutuallyExclusiveWith: [] },
                { id: 'on_delete', label: 'On delete', kind: 'choices', choices: ['CASCADE', 'PROTECT'], mutuallyExclusiveWith: [] },
            ],
        }, {
            id: 'ExtensionField',
            label: 'Extension',
            defaults: { size: 12, enabled: false },
            options: [
                { id: 'size', label: 'Size', kind: 'number', integer: true, mutuallyExclusiveWith: [] },
                { id: 'enabled', label: 'Enabled', kind: 'bool', mutuallyExclusiveWith: [] },
                { id: 'choices', label: 'Options', kind: 'choices', required: true, mutuallyExclusiveWith: [] },
            ],
        }],
        models: [{ value: 'contacts.customer', label: 'Customer' }],
    });
    input.value = JSON.stringify([{ name: 'existing', type: 'ExtensionField', settings: { size: 8 } }]);
    w.eval(script.code);
    const widget = new w.FieldSchemaEditor(root);
    widget.initialize();
    const list = root.querySelector('[data-schema-rows]')!;

    /** Change a control using the same event that the browser dispatches. */
    function edit(scope: Element, selector: string, value: string): void {
        const control = scope.querySelector<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>(selector)!;
        control.value = value;
        control.dispatchEvent(new w.Event(control instanceof w.HTMLSelectElement ? 'change' : 'input', { bubbles: true }));
    }

    let changes = 0;
    root.addEventListener('bloomerp:widget-change', () => { changes += 1; });

    assert.equal(list.querySelector<HTMLInputElement>('[data-schema-setting="size"]')!.value, '8');
    root.querySelector<HTMLButtonElement>('[data-schema-add]')!.click();
    const relation = list.lastElementChild!;
    edit(relation, '[data-schema-name]', 'customer');
    edit(relation, '[data-schema-type]', 'ForeignKey');
    const related = relation.querySelector<HTMLSelectElement>('[data-schema-setting="to"]')!;
    assert.equal(related.validity.valueMissing, true);
    assert.equal(relation.querySelector<HTMLSelectElement>('[data-schema-setting="on_delete"]')!.value, 'CASCADE');
    edit(relation, '[data-schema-setting="to"]', 'contacts.customer');
    edit(relation, '[data-schema-setting="on_delete"]', 'PROTECT');

    root.querySelector<HTMLButtonElement>('[data-schema-add]')!.click();
    const extension = list.lastElementChild!;
    edit(extension, '[data-schema-name]', 'extension');
    edit(extension, '[data-schema-type]', 'ExtensionField');
    assert.equal(extension.querySelector<HTMLInputElement>('[data-schema-setting="size"]')!.value, '12');
    edit(extension, '[data-schema-setting="size"]', '20');
    edit(extension, '[data-schema-setting="choices"]', '[');
    assert.equal(form.checkValidity(), false);
    edit(extension, '[data-schema-setting="choices"]', '[["a","Option A"]]');
    extension.querySelector<HTMLButtonElement>('[data-schema-up]')!.click();
    list.firstElementChild!.querySelector<HTMLButtonElement>('[data-schema-remove]')!.click();

    assert.equal(form.checkValidity(), true);
    const submitted = new w.FormData(form);
    assert.deepEqual([...submitted.keys()], ['schema']);
    const value = submitted.get('schema') as string;
    assert.deepEqual(JSON.parse(value), [
        { name: 'extension', type: 'ExtensionField', settings: { size: 20, enabled: false, choices: [['a', 'Option A']] } },
        { name: 'customer', type: 'ForeignKey', settings: { on_delete: 'PROTECT', to: 'contacts.customer' } },
    ]);

    const state = widget.getSerializableState();
    widget.setValue([]);
    assert.equal(list.children.length, 0);
    const previousChanges = changes;
    widget.setSerializableState(state, true);
    assert.equal(changes, previousChanges + 1);
    assert.equal(input.value, value);
    assert.equal(list.querySelector<HTMLSelectElement>('[data-schema-setting="to"]')!.value, 'contacts.customer');
    dom.window.close();
});
