// Filter editing stays local to the dialog. Only an explicit apply publishes a tree.
(() => {
  'use strict';
  const fields = {
    space:'所属空间',state:'数据状态',any:'任意文本', name:'名称', description:'描述', tags:'标签', content:'文件内容',visual:'画面文字',speech:'视频语音',
    type:'文件类别', size:'文件大小', modified:'修改日期', favorite:'收藏状态', path:'所在路径', shared:'分享状态',
    album:'相册名称',person:'人物',place:'地点',scene:'场景与物体',semantic:'语义搜索',camera:'拍摄设备',taken:'拍摄日期',live:'实况照片'
  };
  const choices = {
    space:{files:'文件空间',photos:'媒体空间'},
    state:{active:'正常',trash:'回收站'},
    live:{true:'实况照片',false:'静态照片'},
    type:{folder:'文件夹', document:'文档', image:'图片', audio:'音频', video:'视频', archive:'压缩包', other:'其他'},
    shared:{true:'有未过期链接',false:'无未过期链接'},
    favorite:{true:'已收藏', false:'未收藏'}
  };
  const textMatches = {contains:'包含', exact:'完全匹配', prefix:'开头是', suffix:'结尾是'};
  const ranges = {taken:{gte:'不早于',lte:'不晚于'},semantic:{similar:'描述画面'},size:{gte:'不小于', lte:'不大于'}, modified:{gte:'不早于', lte:'不晚于'}};
  const units = ['B','KB','MB','GB','TB','PB'];
  const isText = field => !choices[field] && !ranges[field];
  const count = node => node.items ? node.items.reduce((sum,n) => sum + count(n), 0) : 1;

  // Convert decimal SI units as digits to avoid rounding a byte at a threshold.
  function readBytes(value, unit) {
    const s = value.trim();
    if (!/^(?:\d+(?:\.\d*)?|\.\d+)$/.test(s)) return null;
    const [whole, fraction=''] = s.split('.');
    const places = 3 * units.indexOf(unit);
    if (/[1-9]/.test(fraction.slice(places))) return null;
    const digits = whole + fraction.slice(0, places).padEnd(places, '0');
    const bytes = Number(digits);
    return Number.isSafeInteger(bytes) && bytes <= 9e15 ? String(bytes) : null;
  }
  function displaySize(bytes) {
    const i = Math.min(units.length - 1, Math.floor((bytes.length - 1) / 3));
    const point = bytes.length - 3 * i;
    const rest = bytes.slice(point).replace(/0+$/, '');
    return {value:bytes.slice(0,point) + (rest ? '.' + rest : ''), unit:units[i]};
  }

  let nextId = 0;
  const newRule = () => ({field:'any', match:'contains', not:false, value:''});
  function draft(node) {
    const id = ++nextId;
    if (!node) node = {op:'and', items:[newRule()]};
    if (node.items) return {id, op:node.op, not:!!node.not, items:node.items.map(draft)};
    const rule = {...node, id, not:!!node.not};
    if (rule.field === 'size') Object.assign(rule, displaySize(rule.value));
    return rule;
  }
  function serialize(node) {
    if (node.items) return {op:node.op, not:node.not, items:node.items.map(serialize)};
    const {field, match, not, value, unit} = node;
    return {field, match, not, value:field === 'size' ? readBytes(value,unit) : value};
  }
  function errorOf(rule) {
    if (rule.field === 'size' && readBytes(rule.value,rule.unit) === null)
      return '请填写非负数，换算后应为整数字节，且不超过 9 PB。';
    if (['modified','taken'].includes(rule.field) && !/^\d{4}-\d{2}-\d{2}$/.test(rule.value)) return '请选择有效日期。';
    if ((isText(rule.field)||rule.field==='semantic') && Array.from(rule.value).length > 256) return '每个关键词最多 256 个字。';
    return rule.value.trim() ? '' : '请输入关键词。';
  }
  const valid = node => node.items ? node.items.length > 0 && node.items.every(valid) : !errorOf(node);

  function describe(node) {
    if (node.items) {
      const parts = node.items.map(n => {
        const s = describe(n);
        return n.items?.length > 1 && !n.not ? '（' + s + '）' : s;
      });
      const group = parts.join(node.op === 'and' ? ' 且 ' : ' 或 ');
      return node.not ? '排除（' + group + '）' : group;
    }
    const {field, value, match} = node;
    let caption;
    if (choices[field]) caption = choices[field][value];
    else if (field === 'size') {
      const size = displaySize(value);
      caption = '大小' + ranges.size[match] + ' ' + size.value + ' ' + size.unit;
    } else if (ranges[field]) caption = fields[field] + ranges[field][match] + ' ' + value;
    else caption = fields[field] + textMatches[match] + '“' + value + '”';
    return node.not ? '排除（' + caption + '）' : caption;
  }
  window.describeFilters = tree => {
    if (!tree) return '';
    const chars = Array.from(describe(tree));
    return chars.length > 84 ? chars.slice(0, 80).join('') + '…（共 ' + count(tree) + ' 条）' : chars.join('');
  };

  const FilterGroup = {
    name:'FilterGroup',
    props:{group:Object, depth:Number, total:Number, attempted:Boolean},
    emits:['remove'],
    data:() => ({fields, choices, textMatches, ranges, units}),
    methods:{
      errorOf,
      changeField(rule, field) {
        const keepKeyword = isText(rule.field) && isText(field);
        rule.field = field;
        if (keepKeyword) return;
        rule.match = field==='semantic'?'similar':choices[field] ? 'eq' : ranges[field] ? 'gte' : 'contains';
        rule.value = choices[field] ? Object.keys(choices[field])[0] : '';
        if (field === 'size') rule.unit = 'MB';
      },
      add(nested) {
        if (this.total >= 24 || (nested && this.depth >= 4)) return;
        const node = draft(nested ? {op:'or', items:[newRule()]} : newRule());
        this.group.items.push(node);
        this.$nextTick(() => this.$el.querySelector('#filter-field-' + (node.items?.[0] || node).id)?.focus());
      },
      remove(index) {
        this.group.items.splice(index,1);
        if (this.depth > 1 && this.group.items.length === 0) this.$emit('remove');
      }
    },
    template:`
      <fieldset class="filter-group" :aria-label="depth === 1 ? '筛选条件' : '条件分组'">
        <div class="filter-relations">
          <select v-model="group.op" aria-label="条件关系">
            <option value="and">全部满足（与）</option>
            <option value="or">任一满足（或）</option>
          </select>
          <label :class="{excluded:group.not}"><input type="checkbox" v-model="group.not">排除整组（非）</label>
          <button v-if="depth > 1" type="button" class="link danger" @click="$emit('remove')">删除分组</button>
        </div>
        <template v-for="(item,index) in group.items" :key="item.id">
          <filter-group v-if="item.items" :group="item" :depth="depth+1" :total="total"
            :attempted="attempted" @remove="remove(index)"></filter-group>
          <div v-else class="filter-rule" :class="{excluded:item.not}">
            <select :id="'filter-field-'+item.id" aria-label="筛选字段" :value="item.field"
                    @change="changeField(item, $event.target.value)">
              <option v-for="(title,k) in fields" :key="k" :value="k">{{title}}</option>
            </select>
            <select v-if="choices[item.field]" class="filter-choice" v-model="item.value" :aria-label="fields[item.field]">
              <option v-for="(title,k) in choices[item.field]" :key="k" :value="k">{{title}}</option>
            </select>
            <template v-else>
              <select v-model="item.match" aria-label="匹配方式">
                <option v-for="(title,k) in ranges[item.field] || textMatches" :key="k" :value="k">{{title}}</option>
              </select>
              <div class="filter-value">
                <input v-if="item.field==='modified'||item.field==='taken'" type="date" v-model="item.value" :aria-label="fields[item.field]"
                  :aria-invalid="attempted && !!errorOf(item)" :aria-describedby="'filter-error-'+item.id">
                <template v-else-if="item.field==='size'">
                  <input inputmode="decimal" placeholder="大小" maxlength="32" v-model="item.value" aria-label="文件大小"
                    :aria-invalid="attempted && !!errorOf(item)" :aria-describedby="'filter-error-'+item.id">
                  <select v-model="item.unit" aria-label="大小单位"><option v-for="u in units" :key="u">{{u}}</option></select>
                </template>
                <input v-else v-model="item.value" aria-label="关键词" maxlength="512" placeholder="输入关键词"
                  :aria-invalid="attempted && !!errorOf(item)" :aria-describedby="'filter-error-'+item.id">
              </div>
            </template>
            <div class="filter-rule-actions">
              <label><input type="checkbox" v-model="item.not">排除</label>
              <button type="button" class="icon-btn" aria-label="删除条件" title="删除条件" @click="remove(index)">
                <ic n="X"></ic>
              </button>
            </div>
            <small v-if="attempted && errorOf(item)" :id="'filter-error-'+item.id" class="danger">{{errorOf(item)}}</small>
          </div>
        </template>
        <div class="filter-add">
          <button type="button" class="link" :disabled="total >= 24" @click="add(false)">
            <ic n="Plus"></ic>添加条件
          </button>
          <button v-if="depth < 4" type="button" class="link" :disabled="total >= 24" @click="add(true)">
            <ic n="Plus"></ic>添加分组
          </button>
        </div>
      </fieldset>`
  };

  window.SearchFilters = {
    components:{FilterGroup},
    props:{modelValue:Object,scope:String},
    emits:['update:modelValue','apply','clear','cancel'],
    data() { return {tree:draft(this.modelValue), attempted:false} },
    computed:{
      total() { return count(this.tree) },
      preview() { return valid(this.tree) ? describe(serialize(this.tree)) : '' }
    },
    methods:{
      apply() {
        this.attempted = true;
        if (!valid(this.tree)) {
          this.$nextTick(() => this.$el.querySelector('[aria-invalid="true"]')?.focus());
          return;
        }
        const tree = serialize(this.tree);
        this.$emit('update:modelValue',tree);
        this.$emit('apply',tree);
      }
    },
    template:`
      <form class="search-filters" @submit.prevent="apply" novalidate autocomplete="off">
        <div class="line-between">
          <h2 id="search-editor-title">高级搜索</h2>
          <span class="badge">{{total}} / 24 条条件</span>
          <button type="button" class="icon-btn" aria-label="关闭" @click="$emit('cancel')"><ic n="X"></ic></button>
        </div>
        <p class="muted"><strong>{{scope}}</strong>。可在结果页更改范围。视频条件匹配同一文件，可能出现在不同时刻。添加数据状态条件会同时查询正常和回收项。</p>
        <div class="filter-scroll">
          <filter-group :group="tree" :depth="1" :total="total" :attempted="attempted"></filter-group>
        </div>
        <p class="filter-preview">
          <strong>匹配规则</strong>
          {{ preview || (total ? '填写完整后可以在这里核对条件。' : '请添加条件，或清除筛选。') }}
        </p>
        <footer>
          <button type="button" class="link" @click="$emit('clear')">清除筛选</button>
          <button type="button" @click="$emit('cancel')">取消</button>
          <button type="submit" class="btn primary" :disabled="!total">应用筛选</button>
        </footer>
      </form>`
  };
})();
