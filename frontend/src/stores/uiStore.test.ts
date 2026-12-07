import { beforeEach, describe, expect, it } from 'vitest';
import { rightTabsOrLauncher, useUiStore } from './uiStore';

describe('uiStore per-project right tabs (Wave F2)', () => {
  beforeEach(() => {
    useUiStore.setState({
      activeTabProjectId: 'proj-a',
      rightTabsByProject: {},
      activeRightTabIdByProject: {},
      rightTabs: [],
      activeRightTabId: null,
      rightOpen: false,
    });
  });

  it('strictly isolates right tabs per project when switching projects (USR-15)', () => {
    const store = useUiStore.getState();
    store.setActiveTabProject('proj-a');
    store.openFileTab('README.md');
    store.openFileTab('src/app.ts');

    expect(useUiStore.getState().rightTabs.map((t) => t.id)).toEqual([
      'file:README.md',
      'file:src/app.ts',
    ]);

    // Switch to brand-new project B -> clean empty tab state
    useUiStore.getState().setActiveTabProject('proj-b');
    expect(useUiStore.getState().rightTabs).toEqual([]);
    expect(useUiStore.getState().activeRightTabId).toBeNull();

    // Open a tab in project B
    useUiStore.getState().openExtensionsTab();
    expect(useUiStore.getState().rightTabs.map((t) => t.id)).toEqual(['special:extensions']);

    // Switch back to project A -> restores project A tabs intact
    useUiStore.getState().setActiveTabProject('proj-a');
    expect(useUiStore.getState().rightTabs.map((t) => t.id)).toEqual([
      'file:README.md',
      'file:src/app.ts',
    ]);
    expect(useUiStore.getState().activeRightTabId).toBe('file:src/app.ts');
  });

  it('reorders tabs cleanly while preserving active tab (USR-07)', () => {
    const store = useUiStore.getState();
    store.setActiveTabProject('proj-a');
    store.openFileTab('a.py');
    store.openFileTab('b.py');
    store.openFileTab('c.py');
    store.setActiveRightTab('file:a.py');

    useUiStore.getState().reorderRightTabs(0, 2);
    expect(useUiStore.getState().rightTabs.map((t) => t.id)).toEqual([
      'file:b.py',
      'file:c.py',
      'file:a.py',
    ]);
    expect(useUiStore.getState().activeRightTabId).toBe('file:a.py');
  });

  it('opens blank launcher tab and replaces it in place without duplicating special tabs (USR-16)', () => {
    const store = useUiStore.getState();
    store.setActiveTabProject('proj-a');
    store.openFileTab('notes.md');
    store.openLauncherTab();

    const tabs = useUiStore.getState().rightTabs;
    expect(tabs).toHaveLength(2);
    expect(tabs[1]?.kind).toBe('launcher');
    const launcherId = tabs[1]!.id;

    useUiStore.getState().replaceLauncherTab(launcherId, 'extensions');
    expect(useUiStore.getState().rightTabs.map((t) => t.kind)).toEqual(['file', 'extensions']);
    expect(useUiStore.getState().activeRightTabId).toBe('special:extensions');

    // Opening another launcher and selecting extensions again deduplicates cleanly
    useUiStore.getState().openLauncherTab();
    const secondLauncherId = useUiStore.getState().rightTabs[2]!.id;
    useUiStore.getState().replaceLauncherTab(secondLauncherId, 'extensions');
    expect(useUiStore.getState().rightTabs.map((t) => t.kind)).toEqual(['file', 'extensions']);
    expect(useUiStore.getState().activeRightTabId).toBe('special:extensions');
  });

  it('shows the default launcher and selects workspace even while trace is open', () => {
    const store = useUiStore.getState();
    store.toggleRight();
    expect(useUiStore.getState().rightOpen).toBe(true);
    const [defaultLauncher] = rightTabsOrLauncher(useUiStore.getState().rightTabs);
    expect(defaultLauncher).toMatchObject({ kind: 'launcher', title: '新标签页' });
    store.replaceLauncherTab(defaultLauncher!.id, 'workspace');
    expect(useUiStore.getState().activeRightTabId).toBe('special:workspace');
    store.closeRightTab('special:workspace');
    expect(rightTabsOrLauncher(useUiStore.getState().rightTabs)[0]?.kind).toBe('launcher');

    store.openTraceTab();
    store.openLauncherTab();
    store.replaceLauncherTab(useUiStore.getState().activeRightTabId!, 'workspace');
    expect(useUiStore.getState().rightTabs.map((tab) => tab.id)).toEqual(['special:trace', 'special:workspace']);
    expect(useUiStore.getState().activeRightTabId).toBe('special:workspace');

    store.toggleRight();
    store.openFileTab('src/app.ts');
    expect(useUiStore.getState().rightOpen).toBe(true);
    expect(useUiStore.getState().activeRightTabId).toBe('file:src/app.ts');
    store.openLauncherTab();
    store.replaceLauncherTab(useUiStore.getState().activeRightTabId!, 'workspace');
    expect(useUiStore.getState().rightTabs.map((tab) => tab.id)).toEqual([
      'special:trace', 'special:workspace', 'file:src/app.ts',
    ]);
    expect(useUiStore.getState().activeRightTabId).toBe('special:workspace');
  });
});
