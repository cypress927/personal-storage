'use strict';
const SelectionMixin = {
  data: () => ({selection: [], mobileDetail: false}),
  computed: {
    map() { return Object.fromEntries((this.s.nodes || []).map(f => [f.id, f])) },
    selectedIds() { return new Set(this.selection) },
    selected() { return this.selection.length === 1 ? this.map[this.selection[0]] : null },
    pickedRows() { return this.selection.map(id => this.map[id]).filter(Boolean) },
    showDetails() { return this.mobileDetail || (this.prefs.details !== false && this.rows.length > 0) },
    overview() {
      const items = this.selection.length ? this.pickedRows : this.rows;
      const folders = items.filter(f => f.folder).length;
      return {folders, files: items.length - folders};
    },
    allRecycled() { return this.pickedRows.every(f => f.trash) },
    hasRecycled() { return this.pickedRows.some(f => f.trash) },
    allFiles() { return this.pickedRows.every(f => !f.photo) },
    canShare() { return this.pickedRows.every(f => !f.folder && !f.trash) },
    folders() { return this.s.nodes.filter(f => f.folder && !f.trash) },
    parents() { return this.folder ? [{id: 0, name: '我的文件'}, ...this.ancestors(this.folder).slice(0, -1)] : [] },
    referenceView() { return this.searching || ['recent','favorites'].includes(this.page) },
    browser() { return ['files', 'recent', 'favorites', 'trash'].includes(this.page) },
    rows() {
      const search = this.searching;
      if (search && (this.searchBusy || this.searchError)) return [];
      if (this.page === 'recent' && !search) {
        return this.prefs.recents ? (this.prefs.recent || []).map(id => this.map[id]).filter(f => f && !f.trash) : [];
      }
      return this.s.nodes.filter(f => {
        if (search) return !!this.matches[f.id];
        if (this.page === 'trash') return f.trash === f.id && (this.trashScope === 'all' || f.space === this.trashScope);
        if (f.trash) return false;
        return this.page === 'favorites' ? f.fav : f.parent === this.folder;
      }).sort((a, b) => Number(b.folder) - Number(a.folder) || this.compareRows(a, b));
    }
  },
  methods: {
    selectAll(e) { this.selection = e.target.checked ? this.rows.map(f => f.id) : [] },
    select(f) {
      this.selection = [f.id];
      if (innerWidth <= 760) this.enter(f);
    },
    unselect() { this.selection = []; this.mobileDetail = false },
    more(f) { this.selection = [f.id]; this.open('more', f) },
    keepVisible(rows) {
      if (!this.selection.length) return;
      const visible = new Set(rows.map(f => f.id));
      this.keepSelection(id => visible.has(id));
    },
    keepSelection(accept) {
      const kept = this.selection.filter(accept);
      if (kept.length !== this.selection.length) this.selection = kept;
      if (kept.length !== 1) this.mobileDetail = false;
    },
    reconcileBrowser() {
      if (this.folder && (!this.map[this.folder] || this.map[this.folder].trash)) {
        this.folder = 0;
        this.unselect();
      }
      if (!this.selection.length) return;
      // The photo wall and search own their filters. Each reconciles again
      // once the actual visible members or async results are available.
      if (this.browser && !this.searching) this.keepVisible(this.rows);
      else this.keepSelection(id => this.map[id] && (this.searching || !this.map[id].trash));
    },
    // Only recursive operations absorb descendants. Batch rename, for
    // example, must retain both parent and child, in selection order.
    operationItems(mode, item) {
      if (mode === 'purgeAll') return this.rows.slice();
      if (!['move', 'copy', 'restore', 'trash', 'purge', 'rename', 'description', 'tags'].includes(mode)) return [];
      if (item) return [item];
      if (!['move', 'copy', 'trash'].includes(mode) || this.selection.length < 2) return this.pickedRows;
      return this.pickedRows.filter(f => !this.ancestors(f.parent).some(p => this.selectedIds.has(p.id)));
    },
    ancestors(id) {
      const items = [], seen = new Set();
      while (id && this.map[id] && !seen.has(id)) {
        items.push(this.map[id]);
        seen.add(id);
        id = this.map[id].parent;
      }
      return items.reverse();
    },
    pathOf(id) {
      if (id === -1) return '媒体空间';
      return ['我的文件', ...this.ancestors(id).map(f => f.name)].join(' / ');
    },
    subtree(f) {
      if (!f.folder) return [f];
      return this.s.nodes.filter(n => n.trash === f.trash &&
        (n.id === f.id || this.ancestors(n.parent).some(p => p.id === f.id)));
    },
    totalSize(f) { return this.subtree(f).reduce((sum, n) => sum + n.size + n.history, 0) },
    locate(f, versions = false) {
      if (f.photo && !f.trash) {
        this.go('photos');
        this.photoFocus = f.id;
        return;
      }
      if (f.trash) this.goTrash(f.space);
      else this.go('files', f.parent);
      this.selection = [f.id];
      if (versions) this.showVersions(f);
      else this.$nextTick(() => {
        const row = document.querySelector('[data-node="' + f.id + '"]');
        row?.focus({preventScroll: true});
        row?.scrollIntoView({block: 'center'});
      });
    }
  }
};
