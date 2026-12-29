import {createApp,ref,computed,nextTick,onMounted} from 'vue/dist/vue.esm-bundler.js'
import {Plus, CalendarDays, MessageSquare, MessagesSquare, Settings2, Bookmark, Menu as MenuIcon,
  PanelRight, ArrowUpRight, CalendarClock, ArrowRight, Workflow, ChevronRight, LoaderCircle,
  Sparkles, ArrowUp, ChevronLeft, MapPin, X, GraduationCap, BriefcaseBusiness, Leaf,
  Layers, CalendarRange} from 'lucide-vue-next'

const dateOf = s => new Date(s+'T12:00:00')
function shift(s, count) {
  const d = dateOf(s)
  d.setDate(d.getDate()+count)
  return [d.getFullYear(),String(d.getMonth()+1).padStart(2,'0'),String(d.getDate()).padStart(2,'0')].join('-')
}
const week = s => s?'日一二三四五六'[dateOf(s).getDay()]:''
const pretty = s => s?Number(s.slice(5,7))+'月'+Number(s.slice(-2))+'日':''
const hour = new Date().getHours()
const greet = hour < 6 ? '夜深了' : hour < 12 ? '上午好' : hour < 18 ? '下午好' : '晚上好'
const pages = [{name:'协调助手',icon:MessagesSquare},{name:'我的日历',icon:CalendarDays},{name:'长期记忆',icon:Layers}]
const domain = {study:{label:'学习',icon:GraduationCap},work:{label:'工作',icon:BriefcaseBusiness},life:{label:'生活',icon:Leaf}}
const statuses = {accepted:'已执行',stale:'已失效',cancelled:'已取消'}
const kinds = {semantic:'语义记忆',episodic:'情景记忆'}

const error = ref('')
async function api(url,data) {
  const options = data?{method:'POST', body:JSON.stringify(data),headers:{'Content-Type':'application/json'}}:{}
  const response = await fetch('/api/'+url,options)
  if(!response.ok) throw Error('请求失败，请检查输入或重试')
  return url==='chat' ? response : response.json()
}
async function readStream(response, callback) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  let pending='', finished=false
  while(true) {
    const {done,value} = await reader.read()
    if(done) break
    const blocks = (pending+value).split('\n\n')
    pending = blocks.pop()
    for(const block of blocks) {
      const [type,data] = block.split('\n')
      const name = type.slice(7)
      const payload = JSON.parse(data.slice(6))
      if(name==='error') throw Error(payload)
      if(name==='result') finished=true
      callback(name,payload)
    }
  }
  if(!finished) throw Error('连接中断，请查看最近对话')
}

createApp({
  components:{Plus,MessageSquare,Settings2,Bookmark,MenuIcon,PanelRight,ArrowUpRight,CalendarClock,ArrowRight,
    Workflow,ChevronRight,LoaderCircle,Sparkles,ArrowUp,ChevronLeft,MapPin,X},
  setup(){
    const menu=ref(false),panel=ref(false),settings=ref(false),busy=ref(false)
    const page=ref('协调助手'),side=ref('日程'),home=ref({}),day=ref(''),events=ref([])
    const thread=ref(null),draft=ref(''),talk=ref(),messages=ref([]),trace=ref([]),recalled=ref([]),usage=ref(null)
    const memories=ref([]),kind=ref('semantic'),pref=ref('')
    const demo=computed(()=>home.value.mode!=='model')
    const days=computed(()=>day.value ? Array.from({length:7},(_,idx)=>shift(day.value,idx-((dateOf(day.value).getDay()+6)%7))) : [])
    const suggestions=computed(()=>{
      const when=home.value.sample && home.value.sample!==shift(home.value.today,1)?home.value.sample:'明天'
      return [
        {title:'协调日程',text:'帮我协调'+when+'的安排',color:'plan',icon:CalendarRange},
        {title:'查询课表',text:'明天有哪些课程？',color:'study',icon:GraduationCap},
        {title:'查看工作',text:'今天有哪些会议？',color:'work',icon:BriefcaseBusiness}
      ]
    })
    async function refresh(){home.value=await api('home')}
    async function choose(d){
      if(!d) return
      day.value=d
      const items=await api('events/'+d)
      if(day.value===d) events.value=items
    }
    async function go(name){
      page.value=name
      menu.value=panel.value=false
      if(name==='长期记忆') memories.value=await api('memories')
      if(name==='我的日历') side.value='日程'
      await scrollDown()
    }
    async function remember(){
      if(!pref.value.trim()) return
      await api('memories',{body:pref.value.trim()})
      pref.value='';kind.value='semantic';await go('长期记忆')
    }
    async function scrollDown(){
      await nextTick()
      if(talk.value) talk.value.scrollTop=talk.value.scrollHeight
    }
    function fillTrace(meta){
      trace.value=meta?.trace||[]
      recalled.value=meta?.memories||[]
      usage.value=meta?.tokens
    }
    function inspect(meta){
      fillTrace(meta)
      side.value='执行轨迹'
      panel.value=window.innerWidth<=1050
    }
    function fresh(){
      if(busy.value) return
      thread.value=null;messages.value=[];draft.value='';error.value=''
      side.value='日程';fillTrace()
      go('协调助手')
    }
    async function openThread(id){
      if(busy.value) return
      const items=await api('chat/'+id)
      thread.value=id;messages.value=items;draft.value=''
      fillTrace(items.findLast(m=>m.meta?.trace)?.meta)
      await go('协调助手')
    }
    async function send(text){
      text=text.trim()
      if(busy.value||!text) return
      busy.value=true;error.value='';draft.value=''
      const before=messages.value
      messages.value=[...before,{role:'user',body:text}]
      fillTrace();side.value='执行轨迹'
      await go('协调助手')
      let result
      try {
        const response=await api('chat',{thread:thread.value,question:text})
        await readStream(response,(name,payload)=>{
          if(name==='trace') trace.value.push(payload)
          else result=payload
        })
        thread.value=result.thread
        fillTrace(result.meta)
        messages.value=await api('chat/'+result.thread)
        await Promise.all([refresh(),choose(result.meta.route.day)])
      } catch(e) {
        error.value=e.message
        if(!result){ messages.value=before;draft.value=text }
      } finally {busy.value=false;await scrollDown()}
    }
    function enter(e){
      if(!e.isComposing){e.preventDefault();send(draft.value)}
    }
    async function decide(p,decision){
      busy.value=true
      try{
        const result=await api('proposals/'+p.id,{decision})
        if(result.status==='expired') error.value=result.message
        messages.value=await api('chat/'+thread.value)
        await Promise.all([refresh(),choose(p.day)])
        side.value='日程'
      }finally {busy.value=false;await scrollDown()}
    }
    onMounted(async()=>{await refresh();await choose(home.value.today)})
    return {demo,menu,panel,settings,busy,page,pages,side,home,day,events,days,greet,domain,statuses,kinds,
      thread,draft,talk,messages,trace,recalled,usage,memories,kind,pref,suggestions,error,pretty,week,shift,
      choose,go,remember,inspect,fresh,openThread,send,enter,decide}
  }
}).mount('#app')
window.addEventListener('unhandledrejection',()=>error.value='连接失败，请检查本地服务后重试')
