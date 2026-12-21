'use strict';

// One list drives the sidebar, phone navigation, headings and history.
const destinations = [
  ['内容', [
    ['files','Folder','我的文件'], ['photos','Image','媒体空间'],
    ['recent','Clock','最近使用'], ['favorites','Star','收藏']
  ]],
  ['整理', [
    ['library','FolderOpen','整理与查找'], ['shares','Link','分享管理'], ['trash','Trash2','回收站']
  ]],
  ['管理', [
    ['tasks','ListChecks','任务与记录'], ['space','HardDrive','空间'],
    ['settings','SlidersHorizontal','个人设置'], ['admin','Shield','管理员']
  ]]
];
const pageNames = Object.fromEntries(destinations.flatMap(([,items])=>items.map(([id,,name])=>[id,name])));
const sections = {
  tasks: {uploads:'上传空间', work:'文件任务', index:'后台索引', history:'操作记录'},
  space: {usage:'配额明细', analysis:'占用分析', trend:'容量趋势', rules:'自动清理规则'},
  library: {places:'位置与视图', duplicates:'重复文件', similar:'相似图片'},
  settings: {browse:'浏览与动效', upload:'上传与提醒', privacy:'记录与隐私', account:'账号与数据'}
};
const sectionFor = (page,key) => {
  const options=sections[page];
  if(!options)return '';
  return Object.hasOwn(options,key)?key:Object.keys(options)[0];
};

const NavigationMixin = {
  data:()=>({section:'',page:'files',folder:0,query:''}),
  computed:{
    groups(){
      return destinations.map(([name,items])=>[name,items.filter(([id])=>id!=='admin'||this.user?.admin)])
    },
    taskNumbers(){return {uploads:this.pending.length+this.queue.length+this.albumIssues.length,work:this.s.plans.length}},
    taskCount(){return this.taskNumbers.uploads+this.taskNumbers.work},
    mobile(){
      const items=this.groups.flatMap(([,list])=>list);
      return [...['files','photos','tasks'].map(key=>items.find(([id])=>key===id)),['more','Menu','更多']]
    },
    subpages(){return this.photoTools?null:sections[this.page]},
    title(){
      if(this.searching)return '搜索结果';
      if(this.page==='files'&&this.folder)return this.map[this.folder]?.name;
      return pageNames[this.page]||'更多'
    },
    settingsMatches(){
      const q=this.query.trim().toLowerCase();
      if(!q||this.filter||this.visualQuery||this.spaceScope!=='all'||this.lifeScope!=='active'||this.scopeId)return [];
      const matches=[];
      const add=(section,title,part='',extra='')=>{
        if(title.toLowerCase().includes(q)||extra.includes(q))matches.push({section,title,part})
      };
      for(const [page,parts] of Object.entries(sections)){
        const section=pageNames[page];
        add(section,section);
        for(const [part,title] of Object.entries(parts)){
          add(section,title,part);
          if(page==='settings'){
            for(const [field,setting] of Object.entries(personalSettings)){
              if(setting.part===part)add(section,setting.title,part,field==='reduceMotion'?'减少动态效果':'')
            }
          }
        }
      }
      for(const [part,title] of [['rules','文件空间自动清理规则'],['rules','媒体空间自动清理规则'],
        ['analysis','按目录分析'],['trend','记录每日用量'],['trend','清空容量趋势']])add('空间',title,part);
      for(const title of ['常用位置','保存的视图'])add('整理与查找',title,'places');
      if(this.user.admin)for(const [section,fields] of Object.entries(window.adminDestinations)){
        if(section==='外部备份'&&this.s.remote)continue;
        for(const title of new Set([section,...fields]))add(section,title,'admin',title==='访问范围'?'局域网访问':'')
      }
      return matches;
    }
  },
  methods:{
    goSection(page,section){this.go(page,0,true,section)},
    go(page,folder=0,push=true,part=''){
      if(this.$refs.main)this.$refs.main.scrollTop=0;
      this.close();this.releaseVisual();this.resetRange();this.query='';this.filter=null;this.scopeId=0;
      this.problemsOnly=false;this.unselect();this.page=page;this.folder=folder;
      if(page==='library'&&['reports','smart'].includes(part))this.photoTools=part;
      this.section=this.photoTools||sectionFor(page,part);
      if(page==='tasks')this.refresh();
      if(page==='admin'&&push&&this.$refs.admin)this.$nextTick(()=>this.$refs.admin?.restoreSection());
      if(push){
        const hash=page==='files'&&!folder?'/':'#'+page+'/'+(this.section||folder);
        if(location.hash!==hash||history.state?.driveSearch)history.pushState({page,folder},'',hash);
        else history.replaceState({page,folder},'',hash);
      }
      document.title='云盘 · '+[this.title,this.subpages?.[this.section]].filter(Boolean).join(' · ');
    },
    navigate(){
      const [,page,part]=location.hash.match(/^#(\w+)\/(\w+)$/)||[];
      const safe=page==='more'||(Object.hasOwn(pageNames,page)&&(page!=='admin'||this.user?.admin));
      const folder=page==='files'&&this.map[part]?.folder&&!this.map[part].trash?+part:0;
      this.go(safe?page:'files',folder,false,part);
      if(this.page==='admin')this.$refs.admin?.restoreSection();
      if(this.page==='trash')this.trashScope=history.state?.trashScope||'all';
      const search=history.state?.driveSearch;
      if(search&&search.owner===this.user.id){
        this.page='files';this.section='';this.photoTools='';
        const original=this.map[search.folder];
        this.folder=original?.folder&&!original.trash?original.id:0;
        this.restoreRange(search);
        this.scopeId=search.scopeId||0;this.query=search.query;this.filter=search.filter;
      }
    },
    rememberSearch(){
      if(!this.searching||this.visualQuery)return;
      const state={...this.searchRange,originAlbum:this.activeAlbumId,scopeId:this.scopeId,query:this.query,owner:this.user.id,
        filter:this.filter&&JSON.parse(JSON.stringify(this.filter)),folder:this.folder};
      history.replaceState({...history.state,driveSearch:state},'');
    },
    searchChange(){
      this.unselect();
      if(this.page==='photos'){
        this.searchOrigin='photos';this.spaceScope='photos';this.explicitSearch=true;
        this.albumScope=this.activeAlbum?.id||0
      }
      if(this.page==='trash'){this.searchOrigin='trash';this.lifeScope='trash';this.spaceScope=this.trashScope;this.explicitSearch=true}
      if(this.page!=='files'){this.page='files';this.folder=0;this.section=''}
    },
    openSetting({section,title,part}){
      const page=Object.keys(sections).find(key=>pageNames[key]===section);
      this.rememberSearch();
      if(part==='admin'||!page){
        if(!this.user.admin)return;
        this.go('admin');
        this.$nextTick(()=>this.$refs.admin?.go(section,['恢复','迁移'].includes(title)?title:undefined,title,true));
        return;
      }
      this.goSection(page,part);
      this.$nextTick(()=>{
        if(this.page!==page||!title||title===section)return;
        const panel=this.$refs.main.querySelector('.page-scroll');
        if(this.subpages?.[part]===title)this.$refs.sectionNav?.querySelector('[aria-current=page]')?.focus();
        else if(!focusSetting(panel,title))this.error='已进入'+section+'，当前没有可用的“'+title+'”入口。'
      });
    }
  }
};
