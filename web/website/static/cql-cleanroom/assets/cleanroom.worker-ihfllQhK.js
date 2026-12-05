function Z(e){return JSON.stringify(ce(e))}function ce(e){if(e===null||typeof e!="object")return e;if(Array.isArray(e))return e.map(ce);const t=Object.create(null);for(const n of Object.keys(e).sort()){const o=e[n];o!==void 0&&(t[n]=ce(o))}return t}function ne(e){return typeof e=="object"&&e!==null&&!Array.isArray(e)}function Xe(e){return ne(e)&&e.resourceType!=="Library"&&"select"in e&&"resource"in e}function et(e){return ne(e)&&e.resourceType==="Library"}function Ne(e,t,n,o,r){if(t===void 0)return{ok:!1,reason:`no dependency supplied for ${String(e.resource)}`};if(Xe(t)){const s=o[String(e.resource)];return typeof s!="string"?{ok:!1,reason:`no source table mapped for ${String(e.resource)}`}:{ok:!0,key:Z(["vd",e.label,e.resource,s,t])}}if(et(t)){if(r.includes(String(e.resource)))return{ok:!1,reason:`dependency walk revisited ${String(e.resource)}`};const s=t.relatedArtifact??[];if(!Array.isArray(s))return{ok:!1,reason:`relatedArtifact of ${String(e.resource)} is not an array`};const i=[];for(const a of s){if(!ne(a)||typeof a.label!="string"||typeof a.resource!="string")return{ok:!1,reason:`a relatedArtifact of ${String(e.resource)} has no label/resource`};const d=Ne(a,n[a.resource],n,o,[...r,String(e.resource)]);if(!d.ok)return d;i.push(d.key)}return{ok:!0,key:Z(["sv",e.label,e.resource,t,i])}}return{ok:!1,reason:`unrecognised dependency shape for ${String(e.resource)}`}}function tt(e,t,n,o){const r=e.parameter;if(Array.isArray(r)&&r.length>0)return{ok:!1,reason:"the Library declares parameters"};const s=e.relatedArtifact??[];if(!Array.isArray(s))return{ok:!1,reason:"relatedArtifact is not an array"};const i=new Set,a=[];for(const f of s){if(!ne(f)||typeof f.label!="string"||typeof f.resource!="string")return{ok:!1,reason:"a relatedArtifact has no label/resource"};if(i.has(f.label))return{ok:!1,reason:`two relatedArtifact entries share the label ${f.label}`};i.add(f.label);const h=Ne(f,t[f.resource],t,n,[]);if(!h.ok)return h;a.push(o+Z(["block",h.key]))}const{relatedArtifact:d,...p}=e;return{ok:!0,blockKeys:a,queryKey:o+Z(["query",p])}}const rt=64;class nt{constructor(t=rt){this.bound=t,this.namespace=null,this.entries=new Map,this.engineMap=new Map}bind(t){this.namespace!==t&&(this.namespace=t,this.entries.clear(),this.engineMap.clear())}currentNamespace(){return this.namespace}get size(){return this.entries.size}getBlock(t){const n=this.touch(t);return n&&"views"in n?n:void 0}putBlock(t,n){this.put(t,{key:t,views:ae(n)})}getQuery(t){const n=this.touch(t);return n&&"sql"in n?n:void 0}putQuery(t){this.put(t.key,{key:t.key,sql:t.sql,lint:ae(t.lint)})}touch(t){const n=this.entries.get(t);if(n)return this.entries.delete(t),this.entries.set(t,n),ae(n)}put(t,n){for(this.entries.delete(t),this.entries.set(t,n);this.entries.size>this.bound;){const o=this.entries.keys().next();if(o.done)return;this.entries.delete(o.value)}}engineGet(t,n){var o;return(o=this.engineMap.get(t))==null?void 0:o.get(ke(n))}engineSet(t,n){const o=this.engineMap.get(t)??new Map;for(const[r,s]of o)s.createSql!==n.createSql&&o.delete(r);o.set(ke(n.blockKey),{...n}),this.engineMap.set(t,o)}engineDelete(t){this.engineMap.delete(t)}*engineEntries(){for(const[t,n]of this.engineMap)for(const o of n.values())yield[t,o]}}function ke(e){return e??"\0uncacheable"}function ae(e){return JSON.parse(JSON.stringify(e))}const je={kind:"sqlquery"};function ot(e,t){const n=i=>`target must be {kind: "sqlquery"} or {kind: "view", index} with index an integer in 0..${t-1} (the document has ${t} view(s)) — ${i}.`,o=JSON.stringify(e)??String(e);if(typeof e!="object"||e===null||Array.isArray(e))return n(`got ${o}`);const{kind:r,index:s}=e;return r==="sqlquery"?{kind:"sqlquery"}:r!=="view"?n(`kind must be "sqlquery" or "view"; got ${JSON.stringify(r)??String(r)}`):typeof s!="number"||!Number.isInteger(s)?n(`index must be an integer; got ${JSON.stringify(s)??String(s)}`):s<0||s>=t?n(`index ${s} is outside 0..${t-1}`):{kind:"view",index:s}}function st(e,t){const n=i=>`target must be {kind: "node", index} with index an integer in 0..${t-1} (the workspace has ${t} Views and Queries) — ${i}.`,o=JSON.stringify(e)??String(e);if(typeof e!="object"||e===null||Array.isArray(e))return n(`got ${o}`);const{kind:r,index:s}=e;return r!=="node"?n(`kind must be "node"; got ${JSON.stringify(r)??String(r)}`):typeof s!="number"||!Number.isInteger(s)?n(`index must be an integer; got ${JSON.stringify(s)??String(s)}`):s<0||s>=t?n(`index ${s} is outside 0..${t-1}`):{kind:"node",index:s}}function it(e){return e.kind==="view"?{kind:"view",index:0}:{kind:"sqlquery"}}function at(e,t){return e.kind==="sqlquery"?"SQLQuery":t(e.index)}const lt=/\bread_parquet\s*\(\s*'([^']*)'\s*\)/gi;function ct(e){return`"${e.replace(/"/g,'""')}"`}function ut(e,t){return t.size===0?e:e.replace(lt,(n,o)=>{const r=t.get(o);return r===void 0?n:ct(r)})}function $e(e,t){return t.filter(n=>e.includes(n))}function Ee(e,t){return e?{...e}:{code:"evaluation_error",message:t}}function pt(e,t){return typeof e=="object"&&e!==null&&"diagnostic"in e&&"error_type"in e?e:{error_type:t,diagnostic:{code:"evaluation_error",message:e instanceof Error?e.message:String(e)}}}function B(e){return e instanceof Error?e.message:String(e)}async function dt(e){var Se,qe;const{stop_after:t,composition_id:n,library:o,deps:r,tables:s,cache:i,planner:a}=e,d=Array.isArray(o.relatedArtifact)?o.relatedArtifact:[],p=ot(e.target??je,d.length);if(typeof p=="string")return ye({stop_after:t,wheel:e.wheelTag,engine_generation:e.engine_generation,error_type:"ComposeRequestInvalid",code:"compose_request_invalid",message:p});const f=p,h=at(f,l=>{var c;return String((c=d[l])==null?void 0:c.label)}),k=`${e.wheelTag}‖${e.engine_generation}`;i.bind(k);const u={schema:1,ok:!0,stop_after:t,steps:{generate:{status:"not_run",views:[],sql:null,lint:[],reused:[],regenerated:[],query_reused:!1,failed:null},create:{status:"not_run",created:[],reused:[],created_labels:[],dropped:[],create_statements:0,failed:null},execute:{status:"not_run",target:f,target_label:f.kind==="view"?String((Se=d[f.index])==null?void 0:Se.label):"SQLQuery"}},cache:{first_run:!0,mode:"full",planner_calls:0,wheel:e.wheelTag,engine_generation:e.engine_generation},diagnostics:[]},{generate:b,create:_,execute:A}=u.steps,N={library:o,deps:r,tables:s};let y=[],O,C,$=[];const x=tt(o,r,s,k),D=d.map(l=>String(l==null?void 0:l.label)),R=f.kind==="view"?f:null;try{if(R){O="",C=[];const l=D[R.index];if(x.ok){const c=x.blockKeys[R.index];let m=i.getBlock(c);if(m)u.cache.mode="all-cached",b.reused=[l];else{const q=await a.parts([R.index],N);u.cache.planner_calls+=1,i.putBlock(c,q.views),m=i.getBlock(c),u.cache.mode="full",b.regenerated=[l]}y=m.views.map(q=>({view:q,blockKey:c})),u.cache.first_run=b.regenerated.length>0}else{u.cache.mode="uncacheable",u.cache.first_run=!0,b.regenerated=[l];const c=await a.parts([R.index],N);u.cache.planner_calls+=1,y=c.views.map(m=>({view:m,blockKey:null}))}if(y.filter(({view:c})=>c.label===l).length!==1)throw new Error(`the planner's block for "${l}" does not hold exactly one view of that label`)}else if(x.ok){const l=x.blockKeys.map(v=>i.getBlock(v)),c=i.getQuery(x.queryKey),m=l.map((v,g)=>v===void 0?g:-1).filter(v=>v>=0);let q=null;if(m.length>0||!c){const v=[...m];c||v.push("query"),q=await a.parts(v,N),u.cache.planner_calls+=1;const g=m.map(S=>({key:x.blockKeys[S],views:[]})),j=new Map(m.map((S,M)=>[S,g[M]]));for(const S of q.views)j.get(S.root_index).views.push(S);for(const S of g)i.putBlock(S.key,S.views);!c&&q.sql!==void 0&&i.putQuery({key:x.queryKey,sql:q.sql,lint:q.lint??[]})}y=x.blockKeys.flatMap(v=>{var g;return(((g=i.getBlock(v))==null?void 0:g.views)??[]).map(j=>({view:j,blockKey:v}))});const w=i.getQuery(x.queryKey);O=w.sql,C=w.lint,b.reused=D.filter((v,g)=>l[g]!==void 0),b.regenerated=D.filter((v,g)=>l[g]===void 0),b.query_reused=c!==void 0,u.cache.mode=q===null?"all-cached":b.reused.length===0?"full":"partial",u.cache.first_run=b.reused.length===0&&!b.query_reused}else{u.cache.mode="uncacheable",u.cache.first_run=!0,b.regenerated=D;const l=await a.full(N);u.cache.planner_calls+=1,y=l.views.map(c=>({view:c,blockKey:null})),O=l.sql,C=l.lint}}catch(l){const c=pt(l,"PlannerFailure");return b.status="failed",b.failed={error_type:c.error_type},u.ok=!1,u.diagnostics.push(Ee(c.diagnostic,"the planner failed")),u}b.status="ok",b.views=y.map(({view:l})=>({label:l.label,resource:l.resource,create_sql:l.create_sql}));const Y=R?y.find(({view:l})=>l.label===h).view.sql:O;if(b.sql=R?null:O,b.lint=R?[]:C.map(e.lintToDiagnostic),u.diagnostics.push(...b.lint),$=y.map(({view:l})=>l.label),t==="generate")return u.sql=[...y.map(({view:l})=>l.create_sql),Y].join(`;

`),u;const oe=new Map,se=[],Q=l=>ut(l,oe),F=e.remote;if(F&&F.declared.length>0){const l=new Map,c=(w,v)=>{for(const g of F.declared){if(!v.includes(g.url))continue;const j=l.get(g.url)??[];j.push(w),l.set(g.url,j)}};for(const{view:w}of y)c(w.label,w.create_sql);c(e.target_name??h,Y);for(const w of F.declared){const v=l.get(w.url);if(!v)continue;let g;try{g=await F.materialise(w)}catch(j){u.ok=!1,_.status="failed",_.failed={label:e.target_name??h,resource:null,error_type:"RemoteSourceFailed"};const S=[...new Set(v)].map(ie=>`"${ie}"`).join(", "),M=e.target_name??h;return u.diagnostics.push({code:"compose_remote_read_failed",severity:"error",message:`${S} reads the remote file ${w.url}, and it could not be read into this session (${B(j)}); so "${M}" stops rather than answering from a partial map.`}),u}oe.set(w.url,g.table),se.push({url:w.url,table:g.table,status:g.status,release:w.release,size_bytes:w.size_bytes,rows:g.rows??w.row_count,labels:[...new Set(v)]})}const m=[...oe.keys()],q=[...y.flatMap(({view:w})=>$e(Q(w.create_sql),m)),...$e(Q(Y),m)];if(q.length>0)return u.ok=!1,_.status="failed",u.diagnostics.push({code:"compose_remote_read_unsupported",severity:"error",message:`The SQL reads ${[...new Set(q)].join(", ")} in a form this app cannot point at the session's copy (only read_parquet('<url>') is); the run stops rather than re-reading the file on every run.`}),u}se.length>0&&(u.sources=se);const we=Q(Y);u.sql=[...y.map(({view:l})=>Q(l.create_sql)),we].join(`;

`);const I=e.engine;if(!I)throw new Error(`stop_after "${t}" needs an engine`);try{await((qe=e.stage)==null?void 0:qe.call(e))}catch(l){return _.status="failed",_.failed={label:null,resource:null,error_type:"StagingError"},u.ok=!1,u.diagnostics.push({code:"evaluation_error",severity:"error",message:B(l)}),u}if(!R){const l=new Set([...$,...e.document_labels??[]]),c=new Set;for(const[m,q]of i.engineEntries())if(!(q.compositionId!==n||l.has(m)||c.has(m))){c.add(m);try{await I.exec(q.dropSql),i.engineDelete(m),_.dropped.push(m)}catch(w){u.diagnostics.push({code:"compose_retired_view",severity:"warning",message:`Could not drop the retired view "${m}" (${B(w)}); it will be retried on the next run.`})}}}_.status="ok";const ve=l=>[...i.engineEntries()].filter(([c,m])=>c===l&&m.compositionId===n);for(const[l,{view:c,blockKey:m}]of y.entries()){const q=Q(c.create_sql),w=i.engineGet(c.label,m);if(w&&m!==null&&w.createSql===q)try{_.created.push({label:c.label,columns:await I.probeColumns(c.columns_sql)}),_.reused.includes(c.label)||_.reused.push(c.label);continue}catch{}try{await I.exec(q);const v=await I.probeColumns(c.columns_sql);i.engineSet(c.label,{blockKey:m,compositionId:n,dropSql:c.drop_sql,createSql:q}),_.created.push({label:c.label,columns:v}),_.created_labels.push(c.label),_.create_statements+=1}catch(v){const g=new Set([c.label]);for(const S of y.slice(l+1))ve(S.view.label).some(([,M])=>M.createSql!==Q(S.view.create_sql))&&g.add(S.view.label);for(const S of g){const M=ve(S);if(M.length===0)continue;const ie=c.label===S?c.drop_sql:M[0][1].dropSql;try{await I.exec(ie),i.engineDelete(S),u.diagnostics.push({code:"compose_stale_view_removed",severity:"warning",message:S===c.label?`The view "${S}" could not be re-created; its previous definition was dropped so nothing stale answers under that name.`:`The view "${S}" could not be re-created after "${c.label}" failed; its previous definition was dropped so nothing stale answers under that name.`})}catch(Ze){u.diagnostics.push({code:"compose_stale_view_removed",severity:"warning",message:`The view "${S}" could not be re-created, and its PREVIOUS definition could not be dropped either (${B(Ze)}); it may still answer under that name.`})}}const j=await a.wrapCreateFailure(c.label,c.resource,B(v));return _.status="failed",_.failed={label:c.label,resource:c.resource,error_type:j.error_type},u.ok=!1,u.diagnostics.push(Ee(j.diagnostic,"the view could not be created")),u}}if(t==="create")return u;try{const l=await I.query(we);A.status="ok",A.target=f,A.target_label=h,A.columns=l.columns,A.row_count=l.rows.length,l.truncated&&(A.truncated=!0,u.diagnostics.push({code:"compose_result_truncated",severity:"warning",message:`Showing the first ${l.rows.length} rows; the result is larger.`})),u.columns=l.columns,u.rows=l.rows}catch(l){A.status="failed",u.ok=!1;const c=ft(e.remote_reads??{},[...$,h]);u.diagnostics.push({code:c.length>0?"compose_remote_read_failed":"evaluation_error",severity:"error",message:(c.length>0?`${c.map(m=>`"${m.label}" reads ${m.urls.join(", ")}`).join("; ")} — that file could not be read (is the server reachable, and is this page's origin allowed?). `:"")+B(l)})}return u}function ft(e,t){const n=[];for(const o of t){const r=e[o];!r||r.length===0||n.some(s=>s.label===o)||n.push({label:o,urls:r})}return n}function ye(e){const t=e.target??je;return{schema:1,ok:!1,stop_after:e.stop_after,steps:{generate:{status:"failed",views:[],sql:null,lint:[],reused:[],regenerated:[],query_reused:!1,failed:{error_type:e.error_type}},create:{status:"not_run",created:[],reused:[],created_labels:[],dropped:[],create_statements:0,failed:null},execute:{status:"not_run",target:t,target_label:e.target_label??"SQLQuery"}},cache:{first_run:!0,mode:"uncacheable",planner_calls:0,wheel:e.wheel,engine_generation:e.engine_generation},...e.reports?{reports:e.reports}:{},diagnostics:[{code:e.code,severity:"error",message:e.message}]}}function _t(e){const t=s=>`measure_reports must be { reports, provenance }: the session's MeasureReports (reports, an array) with where they came from (provenance { evaluated_at, stale }), or both null when the measure was never evaluated — ${s}.`,n=JSON.stringify(e)??String(e);if(typeof e!="object"||e===null||Array.isArray(e))return t(`got ${n}`);const{reports:o,provenance:r}=e;return r===null?o!==null?t("provenance is null but reports is not (reports without an evaluation are not the session's)"):{reports:null,provenance:null}:typeof r!="object"||Array.isArray(r)||typeof r.evaluated_at!="string"||typeof r.stale!="boolean"?t(`provenance must be { evaluated_at, stale } or null; got ${JSON.stringify(r)??String(r)}`):Array.isArray(o)?{reports:o,provenance:r}:t("provenance is present but reports is not an array (the evaluation's reports are missing)")}let X=null,H=null,Ce=0;function ee(){return Ce}async function P(){X||(H||(H=(async()=>{const{createDuckDBConnection:e}=await import("./duckdb-wasm-pbYOKADz.js"),{conn:t}=await e();await t.query(`
        CREATE TABLE IF NOT EXISTS resources (
          patient_ref VARCHAR,
          resourceType VARCHAR,
          id VARCHAR,
          resource JSON
        )
      `),X={conn:t},Ce+=1})().catch(e=>{throw H=null,e})),await H)}async function mt(e){return await P(),X.conn.query(e)}function V(e,t){if(e==null)return null;const n=typeof e;if(n==="bigint")return t!==void 0&&t>0?Number(e)/Math.pow(10,t):Number(e);if(n==="number"||n==="boolean"||n==="string")return e;if(Array.isArray(e))return e.map(o=>V(o));if(n==="object"){if(typeof e.toArray=="function")return V(e.toArray());const o=String(e);if(/^-?\d+(?:\.\d+)?$/.test(o)){const s=Number(o);return t!==void 0&&t>0?s/Math.pow(10,t):s}const r={};for(const[s,i]of Object.entries(e))typeof i!="function"&&(r[s]=V(i));return r}return String(e)}function yt(e){var r;const t=e.schema.fields.map(s=>s.name),n={};for(const s of e.schema.fields)n[s.name]=s.type.typeId===7?s.scale??((r=s.type)==null?void 0:r.scale)??0:void 0;const o=[];if(typeof e.toArray=="function"){for(const s of e.toArray()){const i={};for(const a of t)i[a]=V(s[a],n[a]);o.push(i)}return{columns:t,rows:o}}throw new Error("duckdb-wasm result exposes neither toArray nor columns")}async function Pe(e){await P();const t=Date.now();let n;try{n=await X.conn.query(e.sql)}catch(i){const a=i instanceof Error?i.message:String(i);return console.error("[executor] SQL failed:",a,"| sql length:",e.sql.length,"| head:",JSON.stringify(e.sql.slice(0,200)),"| tail:",JSON.stringify(e.sql.slice(-120))),JSON.stringify({schema:1,ok:!1,diagnostics:[{code:"evaluation_error",severity:"error",message:a,detail:"duckdb-wasm execution"}]})}const o={evaluate:Date.now()-t},{columns:r,rows:s}=yt(n);if(e.capability==="evaluate_library"){const i={schema:1,ok:!0,patient_count:s.length,columns:r,rows:s,column_types:De(e.column_types,r,e.output_columns??null),timing_ms:{evaluate:o.evaluate}};return e.emit_sql&&(i.sql=e.sql),JSON.stringify(i)}if(e.capability==="run_tests")return JSON.stringify(Ie(s,r,e));if(e.capability==="explain_patient")return JSON.stringify(Je(s,r,e));throw new Error(`unknown execution capability: ${e.capability}`)}function De(e,t,n){const o={};for(const r of t){if(r==="patient_id")continue;const s=(n==null?void 0:n[r])??r;o[r]=e[s]??"Any"}return o}function Me(e,t,n){const o=t.population??t.define??"";if(o in e)return e[o];for(const[r,s]of Object.entries(n??{}))if(s===o)return e[r];return null}function Ie(e,t,n){var d;const o=new Map;for(const p of e){const f=String(p.patient_id??"");o.set(f,p)}const r=[];let s=0;const i=((d=n.tests)==null?void 0:d.cases)??[];for(const p of i){const f=o.get(p.patient);if(!f){r.push({patient:p.patient,target:p.population??p.define??"",expected:p.expect,actual:null,reason:"unknown patient: not present in evaluation results"});continue}const h=Me(f,p,n.output_columns??null);if(h==null){r.push({patient:p.patient,target:p.population??p.define??"",expected:p.expect,actual:null,reason:`unknown population/define column: '${p.population??p.define}'`});continue}const k=!!h;k!==p.expect?r.push({patient:p.patient,target:p.population??p.define??"",expected:p.expect,actual:k,reason:null}):s+=1}const a={};for(const p of t)p!=="patient_id"&&(a[p]=e.filter(f=>f[p]===!0).length);return{schema:1,ok:!0,passed:r.length===0,library:n.library??"",patients_evaluated:e.length,summary:a,tests:{total:i.length,passed:s,failed:r.length,failures:r},timing_ms:{}}}function ue(e){if(!Array.isArray(e))return e;const[t,n,o,r,s,i]=e;return{target:t,attribute:n,value:o,operator:r,threshold:s,trace:Array.isArray(i)?i:[]}}function Je(e,t,n){if(!e.length)return{schema:1,ok:!1,diagnostics:[{code:"not_found",severity:"error",message:`patient '${n.patient_id}' not present in evaluation results`}],patient_id:n.patient_id??"",populations:{},definitions:[]};const o=e[0],r={},s={};for(const i of t){if(i==="patient_id")continue;const a=o[i];if(typeof a=="boolean")r[i]=a;else if(a&&typeof a=="object"&&"result"in a){const d=a;r[i]=!!d.result,s[i]=Array.isArray(d.evidence)?d.evidence.map(ue):[]}else if(Array.isArray(a)&&a.length===2){r[i]=!!a[0];const d=a[1];s[i]=Array.isArray(d)?d.map(ue):[]}}return{schema:1,ok:!0,patient_id:n.patient_id??"",populations:r,definitions:Object.entries(s).map(([i,a])=>({column:i,result:r[i]??null,evidence:a}))}}var ht=Object.freeze({__proto__:null,buildEvidenceEnvelope:Je,buildVerifyEnvelope:Ie,caseValue:Me,engineGeneration:ee,initDuckDB:P,jsonSafe:V,mapColumnTypes:De,namedEvidence:ue,runRaw:mt,runSqlOnDuckDB:Pe});const bt=/^https:\/\/[^\s'"]+$/,gt=/^[0-9a-f]{32}$/;function wt(e,t,n){if(!pe(e))return`${t} must be an object.`;if(typeof e.url!="string"||!bt.test(e.url))return`${t}.url must be an HTTPS file URL.`;if(typeof e.release!="string"||e.release.trim()==="")return`${t}.release must be a non-empty string.`;if(typeof e.md5!="string"||!gt.test(e.md5))return`${t}.md5 must be 32 lowercase hex digits.`;for(const r of["row_count","size_bytes"]){const s=e[r];if(typeof s!="number"||!Number.isSafeInteger(s)||s<=0)return`${t}.${r} must be a positive integer.`}if(!Array.isArray(e.used_by)||e.used_by.length===0)return`${t}.used_by must list the labels of the nodes that read the file.`;const o=new Set(n.nodes.map(r=>r.label));for(const r of e.used_by)if(typeof r!="string"||!o.has(r))return`${t}.used_by names "${String(r)}", which is not a View or Query of this workspace.`;return null}const Qe="http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery",vt="http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLView",Be="sql-query",St="sql-view",qt="http://hl7.org/fhir/uv/sql-on-fhir/CodeSystem/LibraryTypesCodes",kt="application/sql;dialect=duckdb",$t={library:"https://example.org/SQL/"},Et=/^[A-Za-z][A-Za-z0-9_]*$/;function te(e){return e.kind==="query"}function U(e){return e.kind==="view"}function pe(e){return typeof e=="object"&&e!==null&&!Array.isArray(e)}function xt(e){return typeof e!="string"||e===""?"A label is required — it is the table name the SQL references.":Et.test(e)?null:"A label starts with a letter and continues with letters, digits or underscores (it is a table name in SQL)."}function At(e){const t=e%10===1&&e!==11?"st":e%10===2&&e!==12?"nd":e%10===3&&e!==13?"rd":"th";return`${e}${t}`}function W(e,t){return`the ${At(e+1)} View or Query ("${String((t==null?void 0:t.label)??"")}")`}function Tt(e){const t=new Map,n=new Map;for(const[o,r]of e.nodes.entries()){if(!pe(r))return`${W(o,r).replace(/ \("[^"]*"\)$/,"")} must be an object.`;const s=W(o,r),i=xt(r.label);if(i)return`${s}.label: ${i}`;if(typeof r.resource!="string"||r.resource.trim()==="")return`${s}.resource must be a non-empty canonical URL identifying the node.`;const a=t.get(r.label);if(a!==void 0)return`${W(a,e.nodes[a])} and ${s} share the label "${r.label}"; each View and Query needs its own (a label is a table name, and two editors would write one table).`;t.set(r.label,o);const d=n.get(r.resource);if(d!==void 0)return`${W(d,e.nodes[d])} and ${s} share the canonical ${JSON.stringify(r.resource)}; each View and Query needs its own (it is what the Library depends on and what the dependency map is keyed by).`;if(n.set(r.resource,o),r.kind==="query"){if(typeof r.sql!="string"||r.sql.trim()==="")return`${s}.sql must be a non-empty SQL body.`;if(!Array.isArray(r.dependsOn)||!r.dependsOn.every(p=>typeof p=="string"&&p!==""))return`${s}.dependsOn must be an array of labels of other nodes in this composition.`}else if(r.kind==="view"){if(!pe(r.viewDefinition))return`${s}.viewDefinition must be a ViewDefinition object.`}else return`${s}.kind must be "view" or "query" (got ${JSON.stringify(r.kind)}).`;if(r.source!==void 0&&r.source!=="dataset"&&r.source!=="measureReports")return`${s}.source must be "dataset" or "measureReports" (got ${JSON.stringify(r.source)}).`}if(e.sources!==void 0){if(!Array.isArray(e.sources))return"sources must be an array of the files this composition reads beyond its resources.";for(const[o,r]of e.sources.entries()){const s=wt(r,`sources[${o}]`,e);if(s)return s}}return null}function re(e,t){return e.split(/[^A-Za-z0-9]+/).filter(Boolean).map((r,s)=>s===0?r.charAt(0).toLowerCase()+r.slice(1):r.charAt(0).toUpperCase()+r.slice(1)).join("").slice(0,60)||t}function de(e){return e.name.trim().toLowerCase().replace(/[^a-z0-9]+/g,"-").replace(/^-+|-+$/g,"").slice(0,60)||"sqlquery-composition"}function Fe(e){return re(e.name.trim(),"SqlqueryComposition")}function J(e){return e.replace(/[^A-Za-z0-9]+/g,"-").replace(/^-+|-+$/g,"").toLowerCase()}function Ot(e){const t=new TextEncoder().encode(e);let n="";for(const o of t)n+=String.fromCharCode(o);return btoa(n)}function Ve(e){const t={resourceType:"Library",id:e.id,url:e.url,name:e.name,status:"active",type:{coding:[{system:qt,code:e.typeCode}]},meta:{profile:[e.profile]},content:[{contentType:kt,data:Ot(e.sql)}]};return e.title!==void 0&&(t.title=e.title),e.description!==void 0&&(t.description=e.description),t}function Ue(e,t){var n;return{type:"depends-on",label:e,resource:((n=Ke(t,e))==null?void 0:n.resource)??e}}function ze(e,t,n){const o=n==="entry";return{...Ve({id:(o?`${J(de(t))}-${J(e.label)}`:J(e.label)||"sqlview").slice(0,64),url:e.resource,name:o?re(`${Fe(t)} ${e.label}`,"SqlqueryComposition"):re(e.label,"SqlView"),...o?{title:`${t.name} · ${e.label}`}:{},...o&&t.description?{description:t.description}:{},profile:o?Qe:vt,typeCode:o?Be:St,sql:e.sql}),relatedArtifact:e.dependsOn.map(r=>Ue(r,t))}}const Rt="https://sql-on-fhir.org/ig/StructureDefinition/ViewDefinition";function xe(e){return{...e.viewDefinition,url:e.resource,resourceType:Rt}}function Ke(e,t){return e.nodes.find(n=>n.label===t)}function Lt(e,t){const n=[],o=new Set([e.label]),r=s=>{if(te(s))for(const i of s.dependsOn){if(o.has(i))continue;const a=Ke(t,i);a&&(o.add(i),r(a),n.push(a))}};return r(e),{dependencies:n,queries:n.filter(te),views:n.filter(U)}}function Nt(e,t){return te(e)?ze(e,t,"entry"):{...Ve({id:`${J(de(t))}-${J(e.label)}`.slice(0,64),url:`${$t.library}${J(de(t))}-${J(e.label)}`.slice(0,64),name:re(`${Fe(t)} ${e.label}`,"SqlqueryComposition"),profile:Qe,typeCode:Be,sql:`SELECT * FROM "${e.label}"`}),relatedArtifact:[Ue(e.label,t)]}}function Ye(e,t){const n={};if(U(e))return n[e.resource]=xe(e),n;for(const o of Lt(e,t).dependencies)n[o.resource]=te(o)?ze(o,t,"dependency"):xe(o);return n}function jt(){let e=Promise.resolve(),t=0;return Object.defineProperty(o=>{t+=1;const r=e.then(()=>o()),s=()=>{t-=1};return e=r.then(s,s),r},"pending",{get:()=>t})}const Ct=`
import json

try:
    from fhir4ds.sqlquery import plan_sqlquery_parts

    _tables = json.loads(__tables_json)
    plan = plan_sqlquery_parts(
        json.loads(__lib_json),
        json.loads(__deps_json),
        parts=json.loads(__parts_json),
        source_table=lambda canonical: _tables[canonical],
    )
    result = {"ok": True, "plan": plan}
except Exception as exc:
    from fhir4ds.operations.errors import diagnostic_from_exception

    result = {
        "ok": False,
        "error_type": type(exc).__name__,
        "diagnostic": diagnostic_from_exception(exc, context="sqlquery_compose").to_dict(),
    }
json.dumps(result)
`,Pt=`
import json

try:
    from fhir4ds.sqlquery import plan_sqlquery

    _tables = json.loads(__tables_json)
    plan = plan_sqlquery(
        json.loads(__lib_json),
        json.loads(__deps_json),
        source_table=lambda canonical: _tables[canonical],
    )
    result = {"ok": True, "plan": plan}
except Exception as exc:
    from fhir4ds.operations.errors import diagnostic_from_exception

    result = {
        "ok": False,
        "error_type": type(exc).__name__,
        "diagnostic": diagnostic_from_exception(exc, context="sqlquery_compose").to_dict(),
    }
json.dumps(result)
`,Dt=`
import json

from fhir4ds.sqlquery import SQLQueryMaterializationError
from fhir4ds.operations.errors import diagnostic_from_exception

result = None
try:
    raise SQLQueryMaterializationError.for_view(__label, __resource, __message)
except Exception as exc:
    result = {
        "error_type": type(exc).__name__,
        "diagnostic": diagnostic_from_exception(exc, context="sqlquery_compose_create").to_dict(),
    }
json.dumps(result)
`,Mt=`
import json

try:
    import fhir4ds
    from fhir4ds.sqlquery import plan_sqlquery, plan_sqlquery_parts

    if not (callable(plan_sqlquery) and callable(plan_sqlquery_parts)):
        raise ImportError("plan_sqlquery_parts is not callable")
    result = {"ok": True, "reason": None, "version": fhir4ds.__version__}
except Exception as exc:
    result = {"ok": False, "reason": type(exc).__name__ + ": " + str(exc), "version": None}
json.dumps(result)
`;function Ae(e){return{__lib_json:JSON.stringify(e.library),__deps_json:JSON.stringify(e.deps),__tables_json:JSON.stringify(e.tables)}}function It(e){const t=(n,o)=>{let r;try{r=JSON.parse(e(n,o))}catch(i){return Promise.reject({error_type:"PlannerUnavailable",diagnostic:{code:"evaluation_error",message:String(i instanceof Error?i.message:i)}})}const s=r;return s.ok?Promise.resolve(s.plan):Promise.reject({error_type:String(s.error_type),diagnostic:s.diagnostic})};return{parts:(n,o)=>t(Ct,{...Ae(o),__parts_json:JSON.stringify(n)}),full:n=>t(Pt,Ae(n)),wrapCreateFailure:async(n,o,r)=>JSON.parse(e(Dt,{__label:n,__resource:o,__message:r}))}}function Jt(e){try{return JSON.parse(e(Mt,{}))}catch(t){return{ok:!1,reason:String(t instanceof Error?t.message:t),version:null}}}const He="resources",Qt=5e3,G="__cleanroom_compose_reports";function Bt(e,t){const n={};for(const[r,s]of e.nodes.entries())if(U(s)&&s.source===void 0)return{ok:!1,message:`nodes[${r}] ("${s.label}") must say which table it reads: source "dataset" (the loaded resources) or "measureReports" (the CQL output).`};const o=t?Ye(t,e):{};for(const r of Object.keys(o)){const s=e.nodes.find(i=>i.resource===r);s&&U(s)&&(n[r]=s.source==="measureReports"?G:He)}return{ok:!0,tables:n,readsReports:e.nodes.some(r=>U(r)&&r.source==="measureReports")}}const Ft="measure_reports_missing",Vt="This View reads the CQL's MeasureReports, and this session has none yet — evaluate the measure (Run All in the CQL editor) and it runs by itself.",Te="https://cdn.jsdelivr.net/pyodide/v0.27.7/full/";let E=null,he=!1,fe="";const Ut=new nt,z=new Map;let Oe=null,le=null;const K=[];function zt(){he=!0;for(const e of K)e();K.length=0}async function be(){he||await new Promise(e=>K.push(e))}const Kt=jt(),Re=async e=>{try{const t=await Yt(e);self.postMessage(t)}catch(t){self.postMessage({id:e.id,type:e.type,ok:!1,error:t instanceof Error?t.message:String(t)})}};self.onmessage=e=>{const t=e.data;if(t.type==="compose_sqlquery"){Kt(()=>Re(t));return}Re(t)};async function Yt(e){var t;switch(e.type){case"boot":return sr();default:await be()}switch(e.type){case"parse_cql":return L(e,"parse_cql",{text:e.text,include_ast:e.include_ast===!0});case"compare_evidence":return L(e,"compare_evidence",{baseline:e.baseline,current:e.current,output_columns:e.output_columns??null});case"translate_cql":return L(e,"translate_cql",{libraries:e.libraries,main:e.main,audit_mode:e.audit_mode??"none",patient_ids:e.patient_ids??null});case"fhirpath_eval":return L(e,"fhirpath_eval",{path:e.path,resource:e.resource});case"validate_resource":return L(e,"validate_resource",{resource:e.resource});case"resource_schema":return L(e,"resource_schema",{resource_type:e.resource_type});case"resource_schema_tree":return L(e,"resource_schema_tree",{resource_type:e.resource_type,depth:e.depth??null});case"load_dataset":return L(e,"load_dataset",{dataset:e.dataset});case"measure_from_definitions":return L(e,"measure_from_definitions",{libraries:e.libraries,main:e.main,mapping:e.mapping??null,library_urls:e.library_urls??null});case"dependency_closure":return L(e,"dependency_closure",{libraries:e.libraries,main:e.main});case"measure_population_map":return L(e,"measure_population_map",{measure:e.measure});case"measure_report_from_rows":return L(e,"measure_report_from_rows",{measure:e.measure,rows:e.rows,columns:e.columns,period_start:e.period_start??null,period_end:e.period_end??null});case"rows_from_measure_reports":return L(e,"rows_from_measure_reports",{reports:e.reports,population_codes:e.population_codes??null});case"flatten_view":{const n=await Gt(e.view_definition);if(!n.ok)return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify({schema:1,ok:!1,diagnostics:n.diagnostics})};const o=await or(n.sql,e.resources);return{id:e.id,type:e.type,ok:!0,envelope:o}}case"compose_sqlquery":{const n=st(e.target,e.compose.nodes.length);if(typeof n=="string")return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify(ye({stop_after:e.stop_after,wheel:me(),engine_generation:ee(),error_type:"ComposeRequestInvalid",code:"compose_request_invalid",message:n,target:{kind:"view",index:0},target_label:((t=e.compose.nodes[e.compose.nodes.length-1])==null?void 0:t.label)??""}))};const o=await rr(e.compose,e.measure_reports,e.stop_after,e.composition_id,n,e.dataset??null,e.remote_session??null);return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify(o)}}case"evaluate_snippet":return await Ht(e);case"evaluate_library":case"run_tests":case"explain_patient":return await We(e)}}async function Ht(e){var h;const t=e.snippet.trim();if(!t)return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify({schema:1,ok:!1,diagnostics:[{code:"input_error",message:"snippet must be a non-empty string"}]})};const n=(((h=t.match(/^[A-Za-z]+/))==null?void 0:h[0])??"").toLowerCase(),o=new Set(["define","valueset","codesystem","code","parameter","context","using","include"]),r=n==="library",s=o.has(n);let i,a,d=0;if(r)i=t,a=void 0;else if(s){const k=/^\s*define\b/m.exec(e.main.text),_=(k?e.main.text.slice(0,k.index):e.main.text).split(`
`).filter(A=>{var C;const N=(((C=A.match(/^\s*([A-Za-z]+)/))==null?void 0:C[1])??"").toLowerCase();if(!o.has(N))return!0;if(N==="using")return!/^\s*using\b/m.test(t);const y=A.match(/"([^"]+)"|^\s*[A-Za-z]+\s+([A-Za-z][\w-]*)/),O=(y==null?void 0:y[1])??(y==null?void 0:y[2]);return O?!new RegExp(`\\b${N}\\s+"${O}"|\\b${N}\\s+${O}\\b`).test(t):!0}).join(`
`);d=(_.match(/\n/g)??[]).length,i=`${_}${t}
`,a=void 0}else d=(e.main.text.match(/\n/g)??[]).length+(e.main.text.endsWith(`
`)?1:2),i=`${e.main.text}
define "__snippet__":
  (${t})
`,a={snippet:"__snippet__"};const p={...e.main,text:i},f=await We({...e,type:"evaluate_library",main:p,output_columns:a,emit_sql:!0});try{const k=JSON.parse(f.envelope);if(k.cql=i,d>0){const u=t.split(`
`).length;for(const b of k.diagnostics??[]){const _=b.location;_&&(_.start_line!=null&&_.start_line>=d&&(_.start_line=Math.min(_.start_line-d,u)),_.end_line!=null&&_.end_line>=d&&(_.end_line=Math.min(_.end_line-d,u)))}}return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify(k)}}catch{return{id:e.id,type:e.type,ok:!0,envelope:f.envelope}}}async function L(e,t,n){var r;if(t==="load_dataset"){const s=n.dataset;await ge(s);const i=((r=s.resources)==null?void 0:r.length)??0,a={};for(const p of s.resources??[]){const f=p.resourceType??"Unknown";a[f]=(a[f]??0)+1}const d=JSON.stringify({schema:1,ok:!0,resource_counts:a,total:i});return{id:e.id,type:t,ok:!0,envelope:d}}E.globals.set("_op_name",t),E.globals.set("__cleanroom_args",JSON.stringify(n));const o=E.runPython(`
import json
from fhir4ds import operations as _ops
from fhir4ds.operations import LibraryText

class _Envelope:
    """Minimal schema:1 carrier for adapter-composed results."""
    @staticmethod
    def ok(payload):
        class _R:
            def to_dict(self_inner):
                return {"schema": 1, "ok": True, **payload}
        return _R()

    @staticmethod
    def from_error(diag):
        class _R:
            def to_dict(self_inner):
                return {"schema": 1, "ok": False, "diagnostics": [diag.to_dict()]}
        return _R()

_args = json.loads(__cleanroom_args)




def _run(op, a):
    # Per-op signature adapters: operations signatures are NOT uniform
    # (parse_cql is positional text; translate takes LibraryText objects).
    if op == "parse_cql":
        if a.get("include_ast"):
            return _ops.parse_cql(a["text"], include_ast=True)
        return _ops.parse_cql(a["text"])
    if op == "compare_evidence":
        return _ops.compare_evidence(
            a["baseline"], a["current"], output_columns=a.get("output_columns")
        )
    if op == "translate_cql":
        libs = [LibraryText(name=l["name"], text=l["text"]) for l in a["libraries"]]
        main = LibraryText(name=a["main"]["name"], text=a["main"]["text"])
        pids = a.get("patient_ids")
        mode = a.get("audit_mode") or "none"
        if mode in ("population", "full"):
            return _ops.translate_cql(libs, main, audit_mode=mode, patient_ids=pids)
        return _ops.translate_cql(libs, main)
    if op == "fhirpath_eval":
        return _ops.fhirpath_eval(a["path"], a["resource"])
    if op == "validate_resource":
        return _ops.validate_resource(a["resource"])
    if op == "resource_schema":
        return _ops.resource_schema(a["resource_type"])
    if op == "resource_schema_tree":
        return _ops.resource_schema_tree(
            a["resource_type"], depth=a.get("depth")
        )
    if op == "measure_from_definitions":
        libs = [LibraryText(name=l["name"], text=l["text"]) for l in a["libraries"]]
        main = LibraryText(name=a["main"]["name"], text=a["main"]["text"])
        return _ops.measure_from_definitions(
            libs, main, mapping=a.get("mapping"), library_urls=a.get("library_urls")
        )
    if op == "dependency_closure":
        libs = [LibraryText(name=l["name"], text=l["text"]) for l in a["libraries"]]
        main = LibraryText(name=a["main"]["name"], text=a["main"]["text"])
        ordered, missing = _ops.dependency_closure(libs, main)
        return _Envelope.ok({
            "libraries": [{"name": l.name, "text": l.text} for l in ordered],
            "missing": missing,
        })
    if op == "measure_population_map":
        pairs, diag = _ops.measure_population_map(a["measure"])
        if diag is not None:
            return _Envelope.from_error(diag)
        return _Envelope.ok({"pairs": [{"code": c, "define": d} for c, d in pairs]})
    if op == "measure_report_from_rows":
        return _ops.measure_report_from_rows(
            a["measure"], a["rows"], a["columns"],
            period_start=a.get("period_start"),
            period_end=a.get("period_end"),
        )
    if op == "rows_from_measure_reports":
        return _ops.rows_from_measure_reports(
            a["reports"], population_codes=a.get("population_codes")
        )
    raise ValueError(f"unknown op: {op}")

result = _run(_op_name, _args)
json.dumps(result.to_dict())
`);return{id:e.id,type:t,ok:!0,envelope:o}}async function We(e){var d,p;const t=e.type==="explain_patient",n={libraries:e.libraries,main:e.main,audit_mode:t?"full":"population",patient_ids:t?[e.patient_id]:null,output_columns:e.output_columns??null,parameters:e.parameters??null};E.globals.set("__cleanroom_args",JSON.stringify(n)),E.globals.set("_op_name","translate_cql");const o=E.runPython(`
import json
from fhir4ds import operations as _ops
from fhir4ds.operations import LibraryText

_args = json.loads(__cleanroom_args)
_libs = [LibraryText(name=l["name"], text=l["text"]) for l in _args["libraries"]]
_main = LibraryText(name=_args["main"]["name"], text=_args["main"]["text"])
_pids = _args.get("patient_ids")
_mode = _args.get("audit_mode") or "population"
_oc = _args.get("output_columns")
_params = _args.get("parameters")
_r = _ops.translate_cql(_libs, _main, audit_mode=_mode, patient_ids=_pids, output_columns=_oc, parameters=_params)
json.dumps(_r.to_dict())
`),r=JSON.parse(o);if(!r.ok)return{id:e.id,type:e.type,ok:!0,envelope:o};const s=e.dataset;s&&((d=s.resources)!=null&&d.length||(p=s.valueset_resources)!=null&&p.length)&&await ge(s);const i={capability:e.type,library:e.main.name,sql:r.sql,column_types:r.column_types,tests:e.type==="run_tests"?e.tests:null,patient_id:e.type==="explain_patient"?e.patient_id:null,output_columns:e.output_columns??null,emit_sql:e.type==="evaluate_library"&&e.emit_sql===!0},a=await Pe(i);return{id:e.id,type:e.type,ok:!0,envelope:a}}async function ge(e){var n;const t=[];for(const o of e.resources??[]){const r=typeof o.resourceType=="string"?o.resourceType:null,s=typeof o.id=="string"?o.id:null;if(s!==null&&!/^[A-Za-z0-9-.]{1,64}$/.test(s)){console.warn("[loadIntoDuckDB] excluded resource with invalid FHIR id:",JSON.stringify(s).slice(0,80),"resourceType:",r);continue}t.push({patient_ref:r==="Patient"?s:Wt(o),resourceType:r??"",id:s,resource:JSON.stringify(o)})}if(await P(),t.length){const o=["DELETE FROM resources",`
      INSERT INTO resources (patient_ref, resourceType, id, resource)
      SELECT patient_ref, resourceType, id, resource FROM (
        SELECT * FROM (VALUES ${t.map(r=>`(${Le(r.patient_ref)}, ${_e(r.resourceType)}, ${Le(r.id)}, ${_e(String(r.resource))})`).join(", ")})
      ) AS t(patient_ref, resourceType, id, resource)
      `];for(const r of o)try{await T(r)}catch(s){throw console.error("[loadIntoDuckDB] statement failed:",String(s),"| sql:",JSON.stringify(r.slice(0,300))),s}}if((n=e.valueset_resources)!=null&&n.length){const{valuesetToRows:o,seedValuesetCache:r}=await import("./valuesetBridge-CCgFbLYo.js"),{rows:s,warnings:i}=o(e.valueset_resources);for(const a of i)console.warn("[valuesetBridge]",a);await r(s,T)}}function Wt(e){const t=e.subject??e.patient;if(!t||typeof t!="object")return null;const n=t.reference;if(typeof n!="string")return null;const o=n.split("/").filter(Boolean);return o.length>=2&&o[o.length-2]==="Patient"?o[o.length-1]:null}function _e(e){return e===null?"NULL":`'${e.replace(/'/g,"''")}'`}function Le(e){return _e(e)}async function T(e){return(await Promise.resolve().then(function(){return ht})).runRaw(e)}async function Gt(e){await be(),E.globals.set("__vd_json",JSON.stringify(e));const t=E.runPython(`
import json
from fhir4ds.viewdef.parser import parse_view_definition
from fhir4ds.viewdef.generator import SQLGenerator

try:
    vd = parse_view_definition(json.loads(__vd_json))
    gen = SQLGenerator(source_table="__cleanroom_flatten_src")
    sql = gen.generate(vd)
    result = {"ok": True, "sql": sql}
except Exception as exc:
    from fhir4ds.operations.errors import diagnostic_from_exception
    diag = diagnostic_from_exception(exc, context="flatten_view")
    result = {"ok": False, "diagnostics": [diag.to_dict()]}
json.dumps(result)
`);return JSON.parse(t)}const Ge=(e,t)=>{for(const[n,o]of Object.entries(t))E.globals.set(n,o);return E.runPython(e)},Zt={async exec(e){await T(e)},async probeColumns(e){return(await T(e)).schema.fields.map(n=>n.name)},async query(e){const t=`SELECT * FROM (
${e.trim().replace(/;\s*$/,"")}
) AS _compose_capped LIMIT ${Qt+1}`,n=await T(t),o=n.schema.fields.map(s=>s.name),r=await n.toArray();return{columns:o,rows:r.map(s=>{const i={};for(const a of o)i[a]=s[a]===void 0?null:s[a];return JSON.parse(JSON.stringify(i,nr))})}}};function me(){return`7f48633ee072‖${fe}`}function Xt(e){let t=0;for(let o=0;o<e.length;o+=1)t=Math.imul(t,31)+e.charCodeAt(o)>>>0;return`__cr_remote_${(e.split("/").pop()??"source").toLowerCase().replace(/[^a-z0-9]+/g,"_").replace(/^_+|_+$/g,"").slice(0,40)||"source"}_${t.toString(16)}`}async function er(){if(z.size!==0){await P();for(const{table:e}of z.values())try{await T(`DROP TABLE IF EXISTS "${e.replace(/"/g,'""')}"`)}catch(t){console.warn(`[remote source] could not drop "${e}": ${t instanceof Error?t.message:String(t)}`)}z.clear()}}async function tr(e){await P();const t=`${e.url}|${e.release}|${e.md5}`,n=z.get(t);if(n)return{table:n.table,status:"reused",rows:n.rows};const o=Xt(e.url);await T(`CREATE OR REPLACE TABLE "${o.replace(/"/g,'""')}" AS SELECT * FROM read_parquet('${e.url.replace(/'/g,"''")}')`);const r=await T(`SELECT count(*) AS n FROM "${o.replace(/"/g,'""')}"`),[s]=await r.toArray(),i=Number((s==null?void 0:s.n)??e.row_count);return z.set(t,{table:o,rows:i}),{table:o,status:"materialised",rows:i}}async function rr(e,t,n,o,r,s=null,i=null){const a=e.nodes[r.index],d=a?a.label:`nodes[${r.index}]`,p=it(a??{kind:"view"}),f=($,x,D,R)=>ye({stop_after:n,wheel:me(),engine_generation:ee(),error_type:$,code:x,message:D,reports:R,target:p,target_label:d}),h=Tt(e);if(h||!a)return f("ComposeDocumentInvalid","compose_invalid",h??`nodes[${r.index}] does not exist`);const k=_t(t);if(typeof k=="string")return f("ComposeRequestInvalid","compose_request_invalid",k);const u=Bt(e,a);if(!u.ok)return f("ComposeSourceMissing","compose_invalid",u.message);const b=u.tables,_=Ye(a,e),A=u.readsReports,N=Object.values(b).includes(He);if(A&&!k.provenance)return f("MeasureReportsMissing",Ft,Vt,{missing:!0,stale:!1});await be(),Oe!==i&&(await er(),Oe=i);const y=k.provenance,O=y?k.reports:[],C=await dt({stop_after:n,composition_id:o,target:p,document_labels:e.nodes.map($=>$.label),library:Nt(a,e),deps:_,tables:b,cache:Ut,wheelTag:me(),engine_generation:ee(),planner:It(Ge),engine:Zt,stage:async()=>{if(N&&(await P(),await ge(s??{resources:[]})),!A)return;if(await P(),await T(`CREATE OR REPLACE TEMP TABLE ${G} (resource JSON)`),O.length===0){await T(`INSERT INTO ${G} SELECT NULL WHERE false`);return}const $=150;for(let x=0;x<O.length;x+=$){const D=O.slice(x,x+$).map(R=>`('${JSON.stringify(R).replace(/'/g,"''")}')`).join(", ");await T(`INSERT INTO ${G} VALUES ${D}`)}},lintToDiagnostic:$=>({code:"unsupported_feature",severity:"warning",message:`${$.message} (line ${$.line}: ${$.excerpt})`,detail:`lint:${$.code}`,location:{start_line:$.line,start_column:0,end_line:$.line}}),remote:{declared:e.sources??[],materialise:tr},target_name:d});return A&&y&&(C.reports={missing:!1,stale:y.stale,evaluated_at:y.evaluated_at}),C}function nr(e,t){return typeof t=="bigint"?t.toString():t}async function or(e,t){await P();const n=t.map(s=>`('${JSON.stringify(s).replace(/'/g,"''")}')`).join(", "),o=["CREATE OR REPLACE TEMP TABLE __cleanroom_flatten_src (resource JSON)",n?`INSERT INTO __cleanroom_flatten_src VALUES ${n}`:"INSERT INTO __cleanroom_flatten_src SELECT NULL WHERE false"],r={schema:1,ok:!0};try{for(const p of o)await T(p);const s=await T(e),i=s.schema.fields.map(p=>p.name),d=(await s.toArray()).map(p=>{const f={};for(const h of i)f[h]=p[h]===void 0?null:p[h];return f});r.sql=e,r.columns=i,r.rows=JSON.parse(JSON.stringify(d))}catch(s){r.ok=!1,r.diagnostics=[{code:"evaluation_error",severity:"error",message:String(s instanceof Error?s.message:s)}]}finally{try{await T("DROP TABLE IF EXISTS __cleanroom_flatten_src")}catch{}}return JSON.stringify(r)}async function sr(){if(he)return{id:0,type:"boot",ok:!0};le=null;const e=Date.now();try{const{loadPyodide:t}=await import(`${Te}pyodide.mjs`);E=await t({indexURL:Te}),await E.loadPackage(["micropip","duckdb","orjson","pyarrow"]);const n=new URL("./fhir4ds_v2-0.0.28-py3-none-any.whl?v=7f48633ee072",import.meta.url).href;E.globals.set("__wheel_url__",n),await E.runPythonAsync(`
import micropip, json

await micropip.install([
    "antlr4-python3-runtime>=4.10",
    "python-dateutil>=2.8",
])
await micropip.install(__wheel_url__, deps=False)
`),E.runPython(`
# Boot resource assertions (S16): bundled .cql includes AND on-demand SD
# JSONs must resolve in MEMFS or later capabilities crash at first use.
from importlib import resources as _res
for _name in ("FHIRHelpers", "QICoreCommon", "Status"):
    _p = _res.files("fhir4ds.cql.resources.cql").joinpath(_name + ".cql")
    assert _p is not None and _p.is_file(), f"bundled CQL missing: {_name}"

from fhir4ds.cql.paths import get_resource_path as _grp
_sd_dir = _grp("fhir", "r4")
for _rt in ("Patient", "Observation", "Condition", "Encounter", "Procedure",
            "MedicationRequest", "ServiceRequest", "DeviceRequest",
            "CommunicationRequest", "Coverage"):
    _f = _sd_dir / (_rt + ".json")
    assert _f.is_file(), f"StructureDefinition missing in wheel: {_rt}"

import fhir4ds
__wheel_version__ = fhir4ds.__version__
`),fe=E.runPython("__wheel_version__");const o=Jt(Ge);return E.runPython(`
from fhir4ds import operations as _ops
_v = _ops.validate_resource({"resourceType": "Patient", "id": "boot-check"})
assert _v.valid is True, "validate_resource boot smoke failed"
_s = _ops.resource_schema("Patient")
assert _s.ok and any(f["name"] == "gender" for f in _s.fields), \\
    "resource_schema boot smoke failed"
_t = _ops.resource_schema_tree("Observation")
assert _t.ok and any(c["name"] == "valueQuantity" for c in _t.root["children"]), \\
    "resource_schema_tree boot smoke failed"
`),await P(),zt(),{id:0,type:"boot",ok:!0,wheelVersion:fe,bootMs:Date.now()-e,capabilities:{compose:o}}}catch(t){le=t instanceof Error?t.message:String(t);for(const n of K)n();return K.length=0,{id:0,type:"boot",ok:!1,error:le}}}
