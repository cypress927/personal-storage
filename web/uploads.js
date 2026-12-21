'use strict';
const UploadsMixin = (() => {
  const maxPart = 4 * 1024 * 1024;
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  const completed = new Set(['saved', 'cancelled', 'expired']);
  const states = {
    waiting: '等待空间', uploading: '上传中', ready: '已校验，尚未保存', importing: '正在校验',
    saved: '已保存', cancelled: '已放弃', expired: '断点已过期'
  };

  // A second tab can append data while this tab is paused. A retained File
  // needs the same prefix check as one selected after reopening the page.
  async function verifyPrefix(t, file, paused) {
    if (file.size !== t.size) throw Error('文件大小与原文件不同，请重新选择');
    if (!t.received) return;
    const parts = await send({action: 'partList', id: t.id});
    let verified = 0;
    for (const [start, size, hash] of parts) {
      if (paused()) return;
      if (start !== verified || await driveHash(file.slice(start, start + size)) !== hash) {
        throw Error('已上传部分与所选文件不一致，请重新选择原文件');
      }
      verified += size;
    }
    if (verified !== t.received) throw Error('任务已变化，请重新核对进度');
  }

  function uploadJob({file, parent, target, album = 0}, autoSave) {
    return {
      file, parent, album, key: uid(), autoSave,
      target: target?.id || 0, target_rev: target?.rev || 0
    };
  }

  return {
    data: () => ({
      // The queue holds intents without a confirmed server task. Afterwards
      // only the task id binds a local file to its server-side state.
      queue: [], processing: false, queuePaused: false, nextPart: 0,
      uploadFiles: new Map(), running: {}, paused: {}, taskErrors: {},
      uploadTarget: null, resumeId: 0, problemsOnly: false
    }),
    computed: {
      uploadsById() { return new Map(this.s.uploads.map(t => [t.id, t])) },
      pending() { return this.s.uploads.filter(t => !completed.has(t.status)) },
      completed() { return this.s.uploads.filter(t => completed.has(t.status)).slice(0, 60) },
      albumIssues() {
        return this.s.uploads.filter(t => t.status === 'saved' && t.album && t.error &&
          this.map[t.node]?.photo && !this.map[t.node].trash);
      },
      problems() {
        return this.pending.filter(t => this.uploadIssue(t) || t.status === 'waiting' ||
          (t.status === 'importing' && !this.running[t.id]));
      },
      shownPending() { return this.problemsOnly ? this.problems : this.pending }
    },
    watch: {
      'prefs.uploadLimit'() { this.nextPart = 0 }
    },
    methods: {
      resetUploads() {
        this.queue = [];
        this.uploadFiles.clear();
        for (const id of Object.keys(this.running)) this.paused[id] = true;
      },
      reconcileUploads() {
        for (const id of this.uploadFiles.keys()) {
          const task = this.uploadsById.get(id);
          if (!task || !['waiting', 'uploading', 'importing'].includes(task.status)) this.uploadFiles.delete(id);
        }
        for (const id of Object.keys(this.taskErrors)) {
          const task = this.uploadsById.get(+id);
          if (!task || completed.has(task.status)) delete this.taskErrors[id];
        }
      },
      uploadIssue(t) { return this.taskErrors[t.id] || t.error || this.conflict(t) },
      uploadLocation(t) {
        const path = t.path || this.pathOf(t.parent);
        if (!t.album) return path;
        const album = this.albumById[t.album];
        return path + (album ? ' · 相册「' + album.name + '」' : ' · 原相册已删除');
      },
      savedFeedback(result, name) {
        if (result.error) {
          this.error = result.error + ' 在“上传空间”可单独添加。';
          return;
        }
        const album = this.albumById[result.album];
        this.feedback(album ? '已保存到媒体库并加入相册「' + album.name + '」' : '已保存',
          this.map[result.node]?.name || name);
      },
      async keepInLibrary(t) {
        try {
          await this.run({action:'keepInLibrary', id:t.id, rev:t.rev, node:t.node}, t,
            {detail:t.name, success:'已结束本次相册整理，原件保留在媒体库'});
        } catch {}
      },
      status(t) {
        if (t.status === 'uploading' && t.received === t.size) return t.error ? '校验待重试' : '等待校验';
        if (t.status === 'uploading' && !this.running[t.id]) return '已暂停';
        return states[t.status];
      },
      taken(name, parent) {
        return this.s.nodes.some(n => n.name === name && n.parent === parent && !n.trash);
      },
      conflict(t) {
        if (t.status !== 'ready') return '';
        if (t.parent === -1) return t.album && !this.albumById[t.album] ?
          '原相册已删除。请选择其他相册，或仅保存到媒体库。' : '';
        if (t.parent && (!this.map[t.parent] || this.map[t.parent].trash)) return '原位置已不存在，请更换保存位置。';
        if (t.target && (this.map[t.target]?.rev !== t.target_rev || this.map[t.target]?.trash))
          return '原文件已经变化，可以另存为新文件。';
        if (!t.target && this.taken(t.name, t.parent)) return '目标目录已有同名文件，请重命名或更换位置。';
        return '';
      },
      uploadForm(t) {
        const {parent} = t;
        let name = t.name;
        if (parent !== -1 && this.conflict(t)) {
          const p = name.lastIndexOf('.');
          const stem = p > 0 ? name.slice(0, p) : name, ext = p > 0 ? name.slice(p) : '';
          for (let i = 2; this.taken(name, parent); i++) name = stem + ' (' + i + ')' + ext;
        }
        const same = parent === -1 ? null : this.s.nodes.find(n =>
          !n.trash && !n.folder && n.parent === parent && n.name === t.name);
        return {name, parent, same, asNew: !t.target, album: this.albumById[t.album] ? t.album : 0};
      },
      async saveReady(t, form) {
        const {name, asNew, same, discardHistory} = form;
        const parent = asNew ? form.parent : t.parent;
        const result = await this.run({
          action: 'saveUpload', id: t.id, rev: t.rev, name, parent, confirm: true,
          album: parent === -1 ? form.album : 0,
          parentRev: form.snapshot[parent]?.rev || 0,
          target: asNew ? 0 : t.target || same?.id,
          target_rev: asNew ? 0 : t.target_rev || same?.rev,
          discardHistory: !!discardHistory
        }, form);
        this.savedFeedback(result, t.name);
      },

      pick(target = null) {
        this.uploadTarget = target;
        this.$refs.picker.multiple = !target;
        this.openFilePicker(this.$refs.picker);
      },
      pickDirectory() { this.openFilePicker(this.$refs.dirPicker) },
      openFilePicker(input) {
        input.dataset.parent = String(this.folder);
        input.value = '';
        input.click();
      },
      sameFolder(input) {
        if (this.page === 'files' && !this.searching && Number(input.dataset.parent) === this.folder) return true;
        this.error = '未开始上传。原文件夹已变化，请打开目标文件夹后重新选择。';
        return false;
      },
      picked(e) {
        const batch = [...e.target.files];
        e.target.value = '';
        if (this.uploadTarget || this.sameFolder(e.target)) this.pickFiles(batch, this.uploadTarget);
        this.uploadTarget = null;
      },
      pickFiles(batch, target = null) {
        if (batch.length > 1) this.$refs.intake.review(batch, 'files');
        else if (batch.length) this.enqueue([{file: batch[0], parent: target?.parent ?? this.folder, target}]);
      },
      folderPicked(e) {
        const batch = [...e.target.files];
        e.target.value = '';
        if (!batch.length || !this.sameFolder(e.target)) return;
        this.open('mkdirTree');
        Object.assign(this.form, {batch, name: batch[0].webkitRelativePath.split('/')[0]});
      },
      async uploadFolder(form) {
        const {name, parent, batch} = form;
        const sub = file => file.webkitRelativePath.split('/').slice(1, -1).join('/');
        const paths = [...new Set(batch.map(sub))];
        const result = await this.run({
          action: 'mkdirTree', name, parent, parentRev: form.snapshot[parent]?.rev || 0, paths
        }, form);
        this.go('files', result.id);
        this.enqueue(batch.map(file => ({file, parent: result.folders[sub(file)]})));
      },
      dropFiles(e) {
        if (this.searching) {
          this.error = '搜索结果不能接收文件，请打开目标文件夹后上传';
          return;
        }
        if (this.mode || document.querySelector('dialog[open]')) return;
        if (this.page === 'photos') this.addPhotos([...e.dataTransfer.files], this.activeAlbum?.id);
        else if (this.page === 'files') this.$refs.intake.drop(e.dataTransfer);
        else if (e.dataTransfer.files.length) this.error = '未上传。请先打开目标文件夹或媒体空间，再拖入文件。';
      },

      clearQueue() {
        const count = this.queue.length;
        this.queue = [];
        this.queuePaused = false;
        this.feedback('已取消 ' + count + ' 项排队', '已创建的上传任务不受影响');
      },
      reorder(job, remove = false) {
        const index = this.queue.findIndex(item => item.key === job.key);
        if (index < 0) return;
        this.queue.splice(index, 1);
        if (!remove) this.queue.unshift(job);
        if (!this.queue.length) this.queuePaused = false;
        this.feedback(remove ? '已移出排队' : '已移至队首', job.file.name);
      },
      queueToggle() {
        this.queuePaused = !this.queuePaused;
        if (!this.queuePaused) this.processQueue();
        this.feedback(this.queuePaused ? '已暂停排队，当前上传继续' : '已继续排队');
      },
      enqueue(entries, autoSave = this.s.settings.autoSave) {
        for (const entry of entries) this.queue.push(uploadJob(entry, autoSave));
        return this.processQueue();
      },
      async processQueue() {
        if (this.processing || this.queuePaused) return;
        this.processing = true;
        try {
          while (this.queue.length && !this.queuePaused) {
            const job = this.queue.shift();
            try {
              const task = await this.createUpload(job);
              if (task.status === 'waiting') this.error = '可用配额不足，请到上传空间处理';
              else await this.transferUpload(task);
            } catch (e) {
              job.issue = e.message;
              // An unconfirmed request may already own a server task. Replay
              // its exact destination before allowing a change of intent.
              job.unconfirmed = !!(e.unconfirmed || this.readError);
              this.queue.unshift(job);
              this.queuePaused = true;
              if (job.album && !job.unconfirmed) await this.refresh();
              this.fail(e);
            }
          }
        } finally { this.processing = false }
      },
      async createUpload({file, key, parent, album = 0, target = 0, target_rev = 0, autoSave}) {
        const {id} = await this.run({
          action: 'createUpload', key, name: file.name, size: file.size, parent, album, autoSave, target, target_rev
        });
        // A replay returns the original creation receipt. The task may have
        // advanced (even finished) by the time the browser sees it.
        const task = this.uploadsById.get(id);
        if (!task) throw Error('上传任务已变化，请刷新并核对结果');
        if (['waiting', 'uploading'].includes(task.status)) this.uploadFiles.set(id, file);
        return task;
      },
      async extend(t) {
        try { await this.run({action: 'extendUpload', id: t.id, rev: t.rev}) } catch {}
      },
      async retryUpload(t) {
        try {
          await this.run({action: 'retryUpload', id: t.id, rev: t.rev});
          const task = this.uploadsById.get(t.id);
          if (task?.status === 'uploading') this.resumeTask(task);
        } catch {}
      },
      resumeTask(t) {
        if (t.received === t.size || this.uploadFiles.has(t.id)) return this.transferUpload(t);
        this.resumeId = t.id;
        this.$refs.resume.value = '';
        this.$refs.resume.click();
      },
      resumePicked(e) {
        const file = e.target.files[0], task = this.uploadsById.get(this.resumeId);
        e.target.value = '';
        if (task && file) return this.transferUpload(task, file);
      },

      async pace(bytes, id) {
        const rate = this.prefs.uploadLimit;
        if (!rate) return;
        this.nextPart = Math.max(performance.now(), this.nextPart) + bytes * 1000 / (rate * 1024);
        const until = this.nextPart;
        while (performance.now() < until && !this.paused[id] && this.prefs.uploadLimit === rate) {
          await wait(Math.min(until - performance.now(), 150));
        }
      },
      async writeParts(t, file) {
        const {id, size, name} = t;
        const paused = () => this.paused[id];
        // Retain the source for future retries only once it matches.
        this.uploadFiles.delete(id);
        await verifyPrefix(t, file, paused);
        if (paused()) return;
        this.uploadFiles.set(id, file);
        let offset = t.received;
        while (offset < size && !paused()) {
          const limit = this.prefs.uploadLimit;
          const bytes = limit ? Math.min(maxPart, Math.max(16384, limit * 512)) : maxPart;
          const part = file.slice(offset, Math.min(offset + bytes, size));
          await this.pace(part.size, id);
          if (paused()) return;
          const result = await request('/api/part?id=' + id + '&offset=' + offset, part);
          offset += part.size;
          if (result.received !== offset) throw Error('任务已变化，请重新核对进度');
          const row = this.uploadsById.get(id);
          if (row) row.received = offset;
          if (this.prefs.progress !== false) this.feedback('上传中 ' + Math.floor(offset / size * 100) + '%', name, true);
        }
      },
      async transferUpload(t, file = this.uploadFiles.get(t.id)) {
        const {id, name, status, autoSave} = t;
        if (this.running[id]) return;
        this.running[id] = true;
        delete this.taskErrors[id];
        try {
          if (status === 'uploading') {
            this.feedback(t.received ? '正在核对已上传的内容' : '正在上传', name+' · '+this.uploadLocation(t), true);
            // Hand manually staged tasks to the server before the last part.
            if (!t.delegated) await send({action: 'jobResumeUpload', id, rev: t.rev, autoSave});
            if (t.received < t.size) await this.writeParts(t, file);
            if (this.paused[id]) return this.feedback('已暂停上传', name);
          }
          // Verification and the one automatic save belong to the server.
          // A completed zero-byte task can already be ready or saved.
          let result = t;
          if (status === 'uploading' || status === 'importing') {
            this.feedback('正在校验', name, true);
            result = await this.run({action: 'finishUpload', id}, null, {quiet:true});
          }
          if (result.status === 'saved') return this.savedFeedback(result, name);
          if (result.error) throw Error(result.error);
          if (result.status !== 'ready') throw Error('上传任务已变化，请核对结果');
          this.feedback(autoSave ? '已校验，请在上传空间确认保存' : '已上传，等待保存', name);
        } catch (e) {
          const refreshed = await this.refresh();
          const current = this.uploadsById.get(id);
          if (refreshed && current?.status === 'saved') {
            return this.savedFeedback(current, current.name);
          }
          if (current && !completed.has(current.status)) this.taskErrors[id] = current.error || e.message;
          this.error = e.message + ' · 请进入“任务与记录 › 上传空间”处理';
        } finally {
          delete this.running[id];
          delete this.paused[id];
        }
      }
    }
  };
})();
