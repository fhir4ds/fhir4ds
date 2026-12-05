function re(e){return JSON.stringify(_e(e))}function _e(e){if(e===null||typeof e!="object")return e;if(Array.isArray(e))return e.map(_e);const t=Object.create(null);for(const r of Object.keys(e).sort()){const o=e[r];o!==void 0&&(t[r]=_e(o))}return t}function ie(e){return typeof e=="object"&&e!==null&&!Array.isArray(e)}function pt(e){return ie(e)&&e.resourceType!=="Library"&&"select"in e&&"resource"in e}function dt(e){return ie(e)&&e.resourceType==="Library"}function Fe(e,t,r,o,n){if(t===void 0)return{ok:!1,reason:`no dependency supplied for ${String(e.resource)}`};if(pt(t)){const s=o[String(e.resource)];return typeof s!="string"?{ok:!1,reason:`no source table mapped for ${String(e.resource)}`}:{ok:!0,key:re(["vd",e.label,e.resource,s,t])}}if(dt(t)){if(n.includes(String(e.resource)))return{ok:!1,reason:`dependency walk revisited ${String(e.resource)}`};const s=t.relatedArtifact??[];if(!Array.isArray(s))return{ok:!1,reason:`relatedArtifact of ${String(e.resource)} is not an array`};const a=[];for(const l of s){if(!ie(l)||typeof l.label!="string"||typeof l.resource!="string")return{ok:!1,reason:`a relatedArtifact of ${String(e.resource)} has no label/resource`};const d=Fe(l,r[l.resource],r,o,[...n,String(e.resource)]);if(!d.ok)return d;a.push(d.key)}return{ok:!0,key:re(["sv",e.label,e.resource,t,a])}}return{ok:!1,reason:`unrecognised dependency shape for ${String(e.resource)}`}}function ft(e,t,r,o){const n=e.parameter;if(Array.isArray(n)&&n.length>0)return{ok:!1,reason:"the Library declares parameters"};const s=e.relatedArtifact??[];if(!Array.isArray(s))return{ok:!1,reason:"relatedArtifact is not an array"};const a=new Set,l=[];for(const _ of s){if(!ie(_)||typeof _.label!="string"||typeof _.resource!="string")return{ok:!1,reason:"a relatedArtifact has no label/resource"};if(a.has(_.label))return{ok:!1,reason:`two relatedArtifact entries share the label ${_.label}`};a.add(_.label);const h=Fe(_,t[_.resource],t,r,[]);if(!h.ok)return h;l.push(o+re(["block",h.key]))}const{relatedArtifact:d,...p}=e;return{ok:!0,blockKeys:l,queryKey:o+re(["query",p])}}const _t=64;class mt{constructor(t=_t){this.bound=t,this.namespace=null,this.entries=new Map,this.engineMap=new Map}bind(t){this.namespace!==t&&(this.namespace=t,this.entries.clear(),this.engineMap.clear())}currentNamespace(){return this.namespace}get size(){return this.entries.size}getBlock(t){const r=this.touch(t);return r&&"views"in r?r:void 0}putBlock(t,r){this.put(t,{key:t,views:de(r)})}getQuery(t){const r=this.touch(t);return r&&"sql"in r?r:void 0}putQuery(t){this.put(t.key,{key:t.key,sql:t.sql,lint:de(t.lint)})}touch(t){const r=this.entries.get(t);if(r)return this.entries.delete(t),this.entries.set(t,r),de(r)}put(t,r){for(this.entries.delete(t),this.entries.set(t,r);this.entries.size>this.bound;){const o=this.entries.keys().next();if(o.done)return;this.entries.delete(o.value)}}engineGet(t,r){var o;return(o=this.engineMap.get(t))==null?void 0:o.get(Ne(r))}engineSet(t,r){const o=this.engineMap.get(t)??new Map;for(const[n,s]of o)s.createSql!==r.createSql&&o.delete(n);o.set(Ne(r.blockKey),{...r}),this.engineMap.set(t,o)}engineDelete(t){this.engineMap.delete(t)}*engineEntries(){for(const[t,r]of this.engineMap)for(const o of r.values())yield[t,o]}}function Ne(e){return e??"\0uncacheable"}function de(e){return JSON.parse(JSON.stringify(e))}const Ve={kind:"sqlquery"};function yt(e,t){const r=a=>`target must be {kind: "sqlquery"} or {kind: "view", index} with index an integer in 0..${t-1} (the document has ${t} view(s)) — ${a}.`,o=JSON.stringify(e)??String(e);if(typeof e!="object"||e===null||Array.isArray(e))return r(`got ${o}`);const{kind:n,index:s}=e;return n==="sqlquery"?{kind:"sqlquery"}:n!=="view"?r(`kind must be "sqlquery" or "view"; got ${JSON.stringify(n)??String(n)}`):typeof s!="number"||!Number.isInteger(s)?r(`index must be an integer; got ${JSON.stringify(s)??String(s)}`):s<0||s>=t?r(`index ${s} is outside 0..${t-1}`):{kind:"view",index:s}}function ht(e,t){const r=a=>`target must be {kind: "node", index} with index an integer in 0..${t-1} (the workspace has ${t} Views and Queries) — ${a}.`,o=JSON.stringify(e)??String(e);if(typeof e!="object"||e===null||Array.isArray(e))return r(`got ${o}`);const{kind:n,index:s}=e;return n!=="node"?r(`kind must be "node"; got ${JSON.stringify(n)??String(n)}`):typeof s!="number"||!Number.isInteger(s)?r(`index must be an integer; got ${JSON.stringify(s)??String(s)}`):s<0||s>=t?r(`index ${s} is outside 0..${t-1}`):{kind:"node",index:s}}function bt(e){return e.kind==="view"?{kind:"view",index:0}:{kind:"sqlquery"}}function gt(e,t){return e.kind==="sqlquery"?"SQLQuery":t(e.index)}const wt=/\bread_parquet\s*\(\s*'([^']*)'\s*\)/gi;function Ue(e){return`"${e.replace(/"/g,'""')}"`}function St(e,t){return t.size===0?e:e.replace(wt,(r,o)=>{const n=t.get(o);return n===void 0?r:Ue(n)})}function je(e,t){return t.filter(r=>e.includes(r))}function Ce(e,t){return e?{...e}:{code:"evaluation_error",message:t}}function vt(e,t){return typeof e=="object"&&e!==null&&"diagnostic"in e&&"error_type"in e?e:{error_type:t,diagnostic:{code:"evaluation_error",message:e instanceof Error?e.message:String(e)}}}function J(e){return e instanceof Error?e.message:String(e)}async function qt(e){var Te,Ae,Z,Oe,Re,Le;const{stop_after:t,composition_id:r,library:o,deps:n,tables:s,cache:a,planner:l}=e,d=Array.isArray(o.relatedArtifact)?o.relatedArtifact:[],p=yt(e.target??Ve,d.length);if(typeof p=="string")return Se({stop_after:t,wheel:e.wheelTag,engine_generation:e.engine_generation,error_type:"ComposeRequestInvalid",code:"compose_request_invalid",message:p});const _=p,h=gt(_,c=>{var i;return String((i=d[c])==null?void 0:i.label)}),k=`${e.wheelTag}‖${e.engine_generation}`;a.bind(k);const u={schema:1,ok:!0,stop_after:t,steps:{generate:{status:"not_run",views:[],sql:null,lint:[],reused:[],regenerated:[],query_reused:!1,failed:null},create:{status:"not_run",created:[],reused:[],created_labels:[],dropped:[],create_statements:0,failed:null},execute:{status:"not_run",target:_,target_label:_.kind==="view"?String((Te=d[_.index])==null?void 0:Te.label):"SQLQuery"}},cache:{first_run:!0,mode:"full",planner_calls:0,wheel:e.wheelTag,engine_generation:e.engine_generation},diagnostics:[]},{generate:b,create:f,execute:O}=u.steps,P={library:o,deps:n,tables:s};let y=[],L,D,v=[];const T=ft(o,n,s,k),I=d.map(c=>String(c==null?void 0:c.label)),R=_.kind==="view"?_:null;try{if(R){L="",D=[];const c=I[R.index];if(T.ok){const i=T.blockKeys[R.index];let m=a.getBlock(i);if(m)u.cache.mode="all-cached",b.reused=[c];else{const q=await l.parts([R.index],P);u.cache.planner_calls+=1,a.putBlock(i,q.views),m=a.getBlock(i),u.cache.mode="full",b.regenerated=[c]}y=m.views.map(q=>({view:q,blockKey:i})),u.cache.first_run=b.regenerated.length>0}else{u.cache.mode="uncacheable",u.cache.first_run=!0,b.regenerated=[c];const i=await l.parts([R.index],P);u.cache.planner_calls+=1,y=i.views.map(m=>({view:m,blockKey:null}))}if(y.filter(({view:i})=>i.label===c).length!==1)throw new Error(`the planner's block for "${c}" does not hold exactly one view of that label`)}else if(T.ok){const c=T.blockKeys.map(S=>a.getBlock(S)),i=a.getQuery(T.queryKey),m=c.map((S,w)=>S===void 0?w:-1).filter(S=>S>=0);let q=null;if(m.length>0||!i){const S=[...m];i||S.push("query"),q=await l.parts(S,P),u.cache.planner_calls+=1;const w=m.map(A=>({key:T.blockKeys[A],views:[]})),E=new Map(m.map((A,V)=>[A,w[V]]));for(const A of q.views)E.get(A.root_index).views.push(A);for(const A of w)a.putBlock(A.key,A.views);!i&&q.sql!==void 0&&a.putQuery({key:T.queryKey,sql:q.sql,lint:q.lint??[]})}y=T.blockKeys.flatMap(S=>{var w;return(((w=a.getBlock(S))==null?void 0:w.views)??[]).map(E=>({view:E,blockKey:S}))});const g=a.getQuery(T.queryKey);L=g.sql,D=g.lint,b.reused=I.filter((S,w)=>c[w]!==void 0),b.regenerated=I.filter((S,w)=>c[w]===void 0),b.query_reused=i!==void 0,u.cache.mode=q===null?"all-cached":b.reused.length===0?"full":"partial",u.cache.first_run=b.reused.length===0&&!b.query_reused}else{u.cache.mode="uncacheable",u.cache.first_run=!0,b.regenerated=I;const c=await l.full(P);u.cache.planner_calls+=1,y=c.views.map(i=>({view:i,blockKey:null})),L=c.sql,D=c.lint}}catch(c){const i=vt(c,"PlannerFailure");return b.status="failed",b.failed={error_type:i.error_type},u.ok=!1,u.diagnostics.push(Ce(i.diagnostic,"the planner failed")),u}b.status="ok",b.views=y.map(({view:c})=>({label:c.label,resource:c.resource,create_sql:c.create_sql}));const G=R?y.find(({view:c})=>c.label===h).view.sql:L;if(b.sql=R?null:L,b.lint=R?[]:D.map(e.lintToDiagnostic),u.diagnostics.push(...b.lint),v=y.map(({view:c})=>c.label),t==="generate")return u.sql=[...y.map(({view:c})=>c.create_sql),G].join(`;

`),u;const le=new Map,ce=[],B=c=>St(c,le),z=e.remote;if(z&&z.declared.length>0){const c=new Map,i=(g,S)=>{for(const w of z.declared){if(!S.includes(w.url))continue;const E=c.get(w.url)??[];E.push(g),c.set(w.url,E)}};for(const{view:g}of y)i(g.label,g.create_sql);i(e.target_name??h,G);for(const g of z.declared){const S=c.get(g.url);if(!S)continue;let w;try{w=await z.materialise(g)}catch(E){u.ok=!1,f.status="failed",f.failed={label:e.target_name??h,resource:null,error_type:"RemoteSourceFailed"};const A=[...new Set(S)].map(N=>`"${N}"`).join(", "),V=e.target_name??h;return u.diagnostics.push({code:"compose_remote_read_failed",severity:"error",message:`${A} reads the remote file ${g.url}, and it could not be read into this session (${J(E)}); so "${V}" stops rather than answering from a partial map.`}),u}le.set(g.url,w.table),ce.push({url:g.url,table:w.table,status:w.status,release:g.release,size_bytes:g.size_bytes,rows:w.rows??g.row_count,labels:[...new Set(S)]})}const m=[...le.keys()],q=[...y.flatMap(({view:g})=>je(B(g.create_sql),m)),...je(B(G),m)];if(q.length>0)return u.ok=!1,f.status="failed",u.diagnostics.push({code:"compose_remote_read_unsupported",severity:"error",message:`The SQL reads ${[...new Set(q)].join(", ")} in a form this app cannot point at the session's copy (only read_parquet('<url>') is); the run stops rather than re-reading the file on every run.`}),u}ce.length>0&&(u.sources=ce);const Ee=B(G);u.sql=[...y.map(({view:c})=>B(c.create_sql)),Ee].join(`;

`);const M=e.engine;if(!M)throw new Error(`stop_after "${t}" needs an engine`);try{await((Ae=e.stage)==null?void 0:Ae.call(e))}catch(c){return f.status="failed",f.failed={label:null,resource:null,error_type:"StagingError"},u.ok=!1,u.diagnostics.push({code:"evaluation_error",severity:"error",message:J(c)}),u}const lt=new Set(((Oe=(Z=e.session_tables)==null?void 0:Z.held)==null?void 0:Oe.call(Z))??[]);if(!R){const c=new Set([...v,...e.document_labels??[]]),i=new Set;for(const[m,q]of a.engineEntries())if(!(q.compositionId!==r||c.has(m)||i.has(m))){i.add(m);try{await M.exec(q.dropSql),a.engineDelete(m),f.dropped.push(m)}catch(g){u.diagnostics.push({code:"compose_retired_view",severity:"warning",message:`Could not drop the retired view "${m}" (${J(g)}); it will be retried on the next run.`})}}}if(e.session_tables&&!R){const c=new Set([...v,...e.document_labels??[]]);for(const i of lt)if(!c.has(i))try{await((Le=(Re=e.session_tables).release)==null?void 0:Le.call(Re,i))&&f.dropped.push(i)}catch(m){u.diagnostics.push({code:"compose_session_table_dropped",severity:"warning",message:`The session table "${i}" could not be dropped (${J(m)}); it may still answer under that name.`})}}f.status="ok";const xe=c=>[...a.engineEntries()].filter(([i,m])=>i===c&&m.compositionId===r),ue=new Map;for(const{view:c}of y){const i=y.filter(m=>m.view.label!==c.label&&c.sql.includes(Ue(m.view.label))).map(m=>ue.get(m.view.label)??"");ue.set(c.label,`${c.sql}\0${i.join("")}`)}const pe=[];for(const[c,{view:i,blockKey:m}]of y.entries()){const q=B(i.create_sql),g=e.session_tables,S=ue.get(i.label)??"";if(g&&g.reusable({label:i.label,sql:i.sql,signature:S}))try{const E=await g.hold({label:i.label,sql:B(i.sql),signature:S}),A=await M.probeColumns(i.columns_sql);f.created.push({label:i.label,columns:A}),E.status==="reused"?f.reused.includes(i.label)||f.reused.push(i.label):(f.create_statements+=1,f.created_labels.push(i.label)),pe.push({label:i.label,status:E.status,rows:E.rows});continue}catch(E){return f.status="failed",f.failed={label:i.label,resource:i.resource,error_type:"SessionTableFailed"},u.ok=!1,u.diagnostics.push({code:"compose_session_table_failed",severity:"error",message:`"${i.label}" could not be held as a session table (${J(E)}); so "${h}" stops rather than answering from a partial one.`}),u}const w=a.engineGet(i.label,m);if(w&&m!==null&&w.createSql===q)try{f.created.push({label:i.label,columns:await M.probeColumns(i.columns_sql)}),f.reused.includes(i.label)||f.reused.push(i.label);continue}catch{}try{await M.exec(q);const E=await M.probeColumns(i.columns_sql);a.engineSet(i.label,{blockKey:m,compositionId:r,dropSql:i.drop_sql,createSql:q}),f.created.push({label:i.label,columns:E}),f.created_labels.push(i.label),f.create_statements+=1}catch(E){const A=new Set([i.label]);for(const N of y.slice(c+1))xe(N.view.label).some(([,X])=>X.createSql!==B(N.view.create_sql))&&A.add(N.view.label);for(const N of A){const X=xe(N);if(X.length===0)continue;const ct=i.label===N?i.drop_sql:X[0][1].dropSql;try{await M.exec(ct),a.engineDelete(N),u.diagnostics.push({code:"compose_stale_view_removed",severity:"warning",message:N===i.label?`The view "${N}" could not be re-created; its previous definition was dropped so nothing stale answers under that name.`:`The view "${N}" could not be re-created after "${i.label}" failed; its previous definition was dropped so nothing stale answers under that name.`})}catch(ut){u.diagnostics.push({code:"compose_stale_view_removed",severity:"warning",message:`The view "${N}" could not be re-created, and its PREVIOUS definition could not be dropped either (${J(ut)}); it may still answer under that name.`})}}const V=await l.wrapCreateFailure(i.label,i.resource,J(E));return f.status="failed",f.failed={label:i.label,resource:i.resource,error_type:V.error_type},u.ok=!1,u.diagnostics.push(Ce(V.diagnostic,"the view could not be created")),u}}if(pe.length>0&&(u.session_tables=pe),t==="create")return u;try{const c=await M.query(Ee);O.status="ok",O.target=_,O.target_label=h,O.columns=c.columns,O.row_count=c.rows.length,c.truncated&&(O.truncated=!0,u.diagnostics.push({code:"compose_result_truncated",severity:"warning",message:`Showing the first ${c.rows.length} rows; the result is larger.`})),u.columns=c.columns,u.rows=c.rows}catch(c){O.status="failed",u.ok=!1;const i=kt(e.remote_reads??{},[...v,h]);u.diagnostics.push({code:i.length>0?"compose_remote_read_failed":"evaluation_error",severity:"error",message:(i.length>0?`${i.map(m=>`"${m.label}" reads ${m.urls.join(", ")}`).join("; ")} — that file could not be read (is the server reachable, and is this page's origin allowed?). `:"")+J(c)})}return u}function kt(e,t){const r=[];for(const o of t){const n=e[o];!n||n.length===0||r.some(s=>s.label===o)||r.push({label:o,urls:n})}return r}function Se(e){const t=e.target??Ve;return{schema:1,ok:!1,stop_after:e.stop_after,steps:{generate:{status:"failed",views:[],sql:null,lint:[],reused:[],regenerated:[],query_reused:!1,failed:{error_type:e.error_type}},create:{status:"not_run",created:[],reused:[],created_labels:[],dropped:[],create_statements:0,failed:null},execute:{status:"not_run",target:t,target_label:e.target_label??"SQLQuery"}},cache:{first_run:!0,mode:"uncacheable",planner_calls:0,wheel:e.wheel,engine_generation:e.engine_generation},...e.reports?{reports:e.reports}:{},diagnostics:[{code:e.code,severity:"error",message:e.message}]}}function $t(e){const t=s=>`measure_reports must be { reports, provenance }: the session's MeasureReports (reports, an array) with where they came from (provenance { evaluated_at, stale }), or both null when the measure was never evaluated — ${s}.`,r=JSON.stringify(e)??String(e);if(typeof e!="object"||e===null||Array.isArray(e))return t(`got ${r}`);const{reports:o,provenance:n}=e;return n===null?o!==null?t("provenance is null but reports is not (reports without an evaluation are not the session's)"):{reports:null,provenance:null}:typeof n!="object"||Array.isArray(n)||typeof n.evaluated_at!="string"||typeof n.stale!="boolean"?t(`provenance must be { evaluated_at, stale } or null; got ${JSON.stringify(n)??String(n)}`):Array.isArray(o)?{reports:o,provenance:n}:t("provenance is present but reports is not an array (the evaluation's reports are missing)")}let ne=null,ee=null,ze=0;function se(){return ze}async function C(){ne||(ee||(ee=(async()=>{const{createDuckDBConnection:e}=await import("./duckdb-wasm-pbYOKADz.js"),{conn:t}=await e();await t.query(`
        CREATE TABLE IF NOT EXISTS resources (
          patient_ref VARCHAR,
          resourceType VARCHAR,
          id VARCHAR,
          resource JSON
        )
      `),ne={conn:t},ze+=1})().catch(e=>{throw ee=null,e})),await ee)}async function Et(e){return await C(),ne.conn.query(e)}function K(e,t){if(e==null)return null;const r=typeof e;if(r==="bigint")return t!==void 0&&t>0?Number(e)/Math.pow(10,t):Number(e);if(r==="number"||r==="boolean"||r==="string")return e;if(Array.isArray(e))return e.map(o=>K(o));if(r==="object"){if(typeof e.toArray=="function")return K(e.toArray());const o=String(e);if(/^-?\d+(?:\.\d+)?$/.test(o)){const s=Number(o);return t!==void 0&&t>0?s/Math.pow(10,t):s}const n={};for(const[s,a]of Object.entries(e))typeof a!="function"&&(n[s]=K(a));return n}return String(e)}function xt(e){var n;const t=e.schema.fields.map(s=>s.name),r={};for(const s of e.schema.fields)r[s.name]=s.type.typeId===7?s.scale??((n=s.type)==null?void 0:n.scale)??0:void 0;const o=[];if(typeof e.toArray=="function"){for(const s of e.toArray()){const a={};for(const l of t)a[l]=K(s[l],r[l]);o.push(a)}return{columns:t,rows:o}}throw new Error("duckdb-wasm result exposes neither toArray nor columns")}async function Ke(e){await C();const t=Date.now();let r;try{r=await ne.conn.query(e.sql)}catch(a){const l=a instanceof Error?a.message:String(a);return console.error("[executor] SQL failed:",l,"| sql length:",e.sql.length,"| head:",JSON.stringify(e.sql.slice(0,200)),"| tail:",JSON.stringify(e.sql.slice(-120))),JSON.stringify({schema:1,ok:!1,diagnostics:[{code:"evaluation_error",severity:"error",message:l,detail:"duckdb-wasm execution"}]})}const o={evaluate:Date.now()-t},{columns:n,rows:s}=xt(r);if(e.capability==="evaluate_library"){const a={schema:1,ok:!0,patient_count:s.length,columns:n,rows:s,column_types:Ye(e.column_types,n,e.output_columns??null),timing_ms:{evaluate:o.evaluate}};return e.emit_sql&&(a.sql=e.sql),JSON.stringify(a)}if(e.capability==="run_tests")return JSON.stringify(He(s,n,e));if(e.capability==="explain_patient")return JSON.stringify(Ge(s,n,e));throw new Error(`unknown execution capability: ${e.capability}`)}function Ye(e,t,r){const o={};for(const n of t){if(n==="patient_id")continue;const s=(r==null?void 0:r[n])??n;o[n]=e[s]??"Any"}return o}function We(e,t,r){const o=t.population??t.define??"";if(o in e)return e[o];for(const[n,s]of Object.entries(r??{}))if(s===o)return e[n];return null}function He(e,t,r){var d;const o=new Map;for(const p of e){const _=String(p.patient_id??"");o.set(_,p)}const n=[];let s=0;const a=((d=r.tests)==null?void 0:d.cases)??[];for(const p of a){const _=o.get(p.patient);if(!_){n.push({patient:p.patient,target:p.population??p.define??"",expected:p.expect,actual:null,reason:"unknown patient: not present in evaluation results"});continue}const h=We(_,p,r.output_columns??null);if(h==null){n.push({patient:p.patient,target:p.population??p.define??"",expected:p.expect,actual:null,reason:`unknown population/define column: '${p.population??p.define}'`});continue}const k=!!h;k!==p.expect?n.push({patient:p.patient,target:p.population??p.define??"",expected:p.expect,actual:k,reason:null}):s+=1}const l={};for(const p of t)p!=="patient_id"&&(l[p]=e.filter(_=>_[p]===!0).length);return{schema:1,ok:!0,passed:n.length===0,library:r.library??"",patients_evaluated:e.length,summary:l,tests:{total:a.length,passed:s,failed:n.length,failures:n},timing_ms:{}}}function me(e){if(!Array.isArray(e))return e;const[t,r,o,n,s,a]=e;return{target:t,attribute:r,value:o,operator:n,threshold:s,trace:Array.isArray(a)?a:[]}}function Ge(e,t,r){if(!e.length)return{schema:1,ok:!1,diagnostics:[{code:"not_found",severity:"error",message:`patient '${r.patient_id}' not present in evaluation results`}],patient_id:r.patient_id??"",populations:{},definitions:[]};const o=e[0],n={},s={};for(const a of t){if(a==="patient_id")continue;const l=o[a];if(typeof l=="boolean")n[a]=l;else if(l&&typeof l=="object"&&"result"in l){const d=l;n[a]=!!d.result,s[a]=Array.isArray(d.evidence)?d.evidence.map(me):[]}else if(Array.isArray(l)&&l.length===2){n[a]=!!l[0];const d=l[1];s[a]=Array.isArray(d)?d.map(me):[]}}return{schema:1,ok:!0,patient_id:r.patient_id??"",populations:n,definitions:Object.entries(s).map(([a,l])=>({column:a,result:n[a]??null,evidence:l}))}}var Tt=Object.freeze({__proto__:null,buildEvidenceEnvelope:Ge,buildVerifyEnvelope:He,caseValue:We,engineGeneration:se,initDuckDB:C,jsonSafe:K,mapColumnTypes:Ye,namedEvidence:me,runRaw:Et,runSqlOnDuckDB:Ke});const At=/^https:\/\/[^\s'"]+$/,Ot=/^[0-9a-f]{32}$/;function Rt(e,t,r){if(!ye(e))return`${t} must be an object.`;if(typeof e.url!="string"||!At.test(e.url))return`${t}.url must be an HTTPS file URL.`;if(typeof e.release!="string"||e.release.trim()==="")return`${t}.release must be a non-empty string.`;if(typeof e.md5!="string"||!Ot.test(e.md5))return`${t}.md5 must be 32 lowercase hex digits.`;for(const n of["row_count","size_bytes"]){const s=e[n];if(typeof s!="number"||!Number.isSafeInteger(s)||s<=0)return`${t}.${n} must be a positive integer.`}if(!Array.isArray(e.used_by)||e.used_by.length===0)return`${t}.used_by must list the labels of the nodes that read the file.`;const o=new Set(r.nodes.map(n=>n.label));for(const n of e.used_by)if(typeof n!="string"||!o.has(n))return`${t}.used_by names "${String(n)}", which is not a View or Query of this workspace.`;return null}const Ze="http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery",Lt="http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLView",Xe="sql-query",Nt="sql-view",jt="http://hl7.org/fhir/uv/sql-on-fhir/CodeSystem/LibraryTypesCodes",Ct="application/sql;dialect=duckdb",Pt={library:"https://example.org/SQL/"},Dt=/^[A-Za-z][A-Za-z0-9_]*$/;function oe(e){return e.kind==="query"}function Y(e){return e.kind==="view"}function ye(e){return typeof e=="object"&&e!==null&&!Array.isArray(e)}function It(e){return typeof e!="string"||e===""?"A label is required — it is the table name the SQL references.":Dt.test(e)?null:"A label starts with a letter and continues with letters, digits or underscores (it is a table name in SQL)."}function Mt(e){const t=e%10===1&&e!==11?"st":e%10===2&&e!==12?"nd":e%10===3&&e!==13?"rd":"th";return`${e}${t}`}function te(e,t){return`the ${Mt(e+1)} View or Query ("${String((t==null?void 0:t.label)??"")}")`}function Jt(e){const t=new Map,r=new Map;for(const[o,n]of e.nodes.entries()){if(!ye(n))return`${te(o,n).replace(/ \("[^"]*"\)$/,"")} must be an object.`;const s=te(o,n),a=It(n.label);if(a)return`${s}.label: ${a}`;if(typeof n.resource!="string"||n.resource.trim()==="")return`${s}.resource must be a non-empty canonical URL identifying the node.`;const l=t.get(n.label);if(l!==void 0)return`${te(l,e.nodes[l])} and ${s} share the label "${n.label}"; each View and Query needs its own (a label is a table name, and two editors would write one table).`;t.set(n.label,o);const d=r.get(n.resource);if(d!==void 0)return`${te(d,e.nodes[d])} and ${s} share the canonical ${JSON.stringify(n.resource)}; each View and Query needs its own (it is what the Library depends on and what the dependency map is keyed by).`;if(r.set(n.resource,o),n.kind==="query"){if(typeof n.sql!="string"||n.sql.trim()==="")return`${s}.sql must be a non-empty SQL body.`;if(!Array.isArray(n.dependsOn)||!n.dependsOn.every(p=>typeof p=="string"&&p!==""))return`${s}.dependsOn must be an array of labels of other nodes in this composition.`}else if(n.kind==="view"){if(!ye(n.viewDefinition))return`${s}.viewDefinition must be a ViewDefinition object.`}else return`${s}.kind must be "view" or "query" (got ${JSON.stringify(n.kind)}).`;if(n.source!==void 0&&n.source!=="dataset"&&n.source!=="measureReports")return`${s}.source must be "dataset" or "measureReports" (got ${JSON.stringify(n.source)}).`}if(e.sources!==void 0){if(!Array.isArray(e.sources))return"sources must be an array of the files this composition reads beyond its resources.";for(const[o,n]of e.sources.entries()){const s=Rt(n,`sources[${o}]`,e);if(s)return s}}return null}function ae(e,t){return e.split(/[^A-Za-z0-9]+/).filter(Boolean).map((n,s)=>s===0?n.charAt(0).toLowerCase()+n.slice(1):n.charAt(0).toUpperCase()+n.slice(1)).join("").slice(0,60)||t}function he(e){return e.name.trim().toLowerCase().replace(/[^a-z0-9]+/g,"-").replace(/^-+|-+$/g,"").slice(0,60)||"sqlquery-composition"}function et(e){return ae(e.name.trim(),"SqlqueryComposition")}function F(e){return e.replace(/[^A-Za-z0-9]+/g,"-").replace(/^-+|-+$/g,"").toLowerCase()}function Qt(e){const t=new TextEncoder().encode(e);let r="";for(const o of t)r+=String.fromCharCode(o);return btoa(r)}function tt(e){const t={resourceType:"Library",id:e.id,url:e.url,name:e.name,status:"active",type:{coding:[{system:jt,code:e.typeCode}]},meta:{profile:[e.profile]},content:[{contentType:Ct,data:Qt(e.sql)}]};return e.title!==void 0&&(t.title=e.title),e.description!==void 0&&(t.description=e.description),t}function rt(e,t){var r;return{type:"depends-on",label:e,resource:((r=st(t,e))==null?void 0:r.resource)??e}}function nt(e,t,r){const o=r==="entry";return{...tt({id:(o?`${F(he(t))}-${F(e.label)}`:F(e.label)||"sqlview").slice(0,64),url:e.resource,name:o?ae(`${et(t)} ${e.label}`,"SqlqueryComposition"):ae(e.label,"SqlView"),...o?{title:`${t.name} · ${e.label}`}:{},...o&&t.description?{description:t.description}:{},profile:o?Ze:Lt,typeCode:o?Xe:Nt,sql:e.sql}),relatedArtifact:e.dependsOn.map(n=>rt(n,t))}}const Bt="https://sql-on-fhir.org/ig/StructureDefinition/ViewDefinition";function Pe(e){return{...e.viewDefinition,url:e.resource,resourceType:Bt}}function st(e,t){return e.nodes.find(r=>r.label===t)}function Ft(e,t){const r=[],o=new Set([e.label]),n=s=>{if(oe(s))for(const a of s.dependsOn){if(o.has(a))continue;const l=st(t,a);l&&(o.add(a),n(l),r.push(l))}};return n(e),{dependencies:r,queries:r.filter(oe),views:r.filter(Y)}}function Vt(e,t){return oe(e)?nt(e,t,"entry"):{...tt({id:`${F(he(t))}-${F(e.label)}`.slice(0,64),url:`${Pt.library}${F(he(t))}-${F(e.label)}`.slice(0,64),name:ae(`${et(t)} ${e.label}`,"SqlqueryComposition"),profile:Ze,typeCode:Xe,sql:`SELECT * FROM "${e.label}"`}),relatedArtifact:[rt(e.label,t)]}}function ot(e,t){const r={};if(Y(e))return r[e.resource]=Pe(e),r;for(const o of Ft(e,t).dependencies)r[o.resource]=oe(o)?nt(o,t,"dependency"):Pe(o);return r}function Ut(){let e=Promise.resolve(),t=0;return Object.defineProperty(o=>{t+=1;const n=e.then(()=>o()),s=()=>{t-=1};return e=n.then(s,s),n},"pending",{get:()=>t})}const zt=`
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
`,Kt=`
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
`,Yt=`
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
`,Wt=`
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
`;function De(e){return{__lib_json:JSON.stringify(e.library),__deps_json:JSON.stringify(e.deps),__tables_json:JSON.stringify(e.tables)}}function Ht(e){const t=(r,o)=>{let n;try{n=JSON.parse(e(r,o))}catch(a){return Promise.reject({error_type:"PlannerUnavailable",diagnostic:{code:"evaluation_error",message:String(a instanceof Error?a.message:a)}})}const s=n;return s.ok?Promise.resolve(s.plan):Promise.reject({error_type:String(s.error_type),diagnostic:s.diagnostic})};return{parts:(r,o)=>t(zt,{...De(o),__parts_json:JSON.stringify(r)}),full:r=>t(Kt,De(r)),wrapCreateFailure:async(r,o,n)=>JSON.parse(e(Yt,{__label:r,__resource:o,__message:n}))}}function Gt(e){try{return JSON.parse(e(Wt,{}))}catch(t){return{ok:!1,reason:String(t instanceof Error?t.message:t),version:null}}}const ve="resources",Zt=5e3,U="__cleanroom_compose_reports";function Xt(e,t){const r={};for(const[n,s]of e.nodes.entries())if(Y(s)&&s.source===void 0)return{ok:!1,message:`nodes[${n}] ("${s.label}") must say which table it reads: source "dataset" (the loaded resources) or "measureReports" (the CQL output).`};const o=t?ot(t,e):{};for(const n of Object.keys(o)){const s=e.nodes.find(a=>a.resource===n);s&&Y(s)&&(r[n]=s.source==="measureReports"?U:ve)}return{ok:!0,tables:r,readsReports:e.nodes.some(n=>Y(n)&&n.source==="measureReports")}}const er="measure_reports_missing",tr="This View reads the CQL's MeasureReports, and this session has none yet — evaluate the measure (Run All in the CQL editor) and it runs by itself.",Ie="https://cdn.jsdelivr.net/pyodide/v0.27.7/full/";let x=null,qe=!1,be="";const rr=new mt,W=new Map;let Me=null;const Q=new Map,nr=new Set([ve,U]);let fe=null;const H=[];function sr(){qe=!0;for(const e of H)e();H.length=0}async function ke(){qe||await new Promise(e=>H.push(e))}const or=Ut(),Je=async e=>{try{const t=await ar(e);self.postMessage(t)}catch(t){self.postMessage({id:e.id,type:e.type,ok:!1,error:t instanceof Error?t.message:String(t)})}};self.onmessage=e=>{const t=e.data;if(t.type==="compose_sqlquery"){or(()=>Je(t));return}Je(t)};async function ar(e){var t;switch(e.type){case"boot":return wr();default:await ke()}switch(e.type){case"parse_cql":return j(e,"parse_cql",{text:e.text,include_ast:e.include_ast===!0});case"compare_evidence":return j(e,"compare_evidence",{baseline:e.baseline,current:e.current,output_columns:e.output_columns??null});case"translate_cql":return j(e,"translate_cql",{libraries:e.libraries,main:e.main,audit_mode:e.audit_mode??"none",patient_ids:e.patient_ids??null});case"fhirpath_eval":return j(e,"fhirpath_eval",{path:e.path,resource:e.resource});case"validate_resource":return j(e,"validate_resource",{resource:e.resource});case"resource_schema":return j(e,"resource_schema",{resource_type:e.resource_type});case"resource_schema_tree":return j(e,"resource_schema_tree",{resource_type:e.resource_type,depth:e.depth??null});case"load_dataset":return j(e,"load_dataset",{dataset:e.dataset});case"measure_from_definitions":return j(e,"measure_from_definitions",{libraries:e.libraries,main:e.main,mapping:e.mapping??null,library_urls:e.library_urls??null});case"dependency_closure":return j(e,"dependency_closure",{libraries:e.libraries,main:e.main});case"measure_population_map":return j(e,"measure_population_map",{measure:e.measure});case"measure_report_from_rows":return j(e,"measure_report_from_rows",{measure:e.measure,rows:e.rows,columns:e.columns,period_start:e.period_start??null,period_end:e.period_end??null});case"rows_from_measure_reports":return j(e,"rows_from_measure_reports",{reports:e.reports,population_codes:e.population_codes??null});case"flatten_view":{const r=await cr(e.view_definition);if(!r.ok)return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify({schema:1,ok:!1,diagnostics:r.diagnostics})};const o=await gr(r.sql,e.resources);return{id:e.id,type:e.type,ok:!0,envelope:o}}case"compose_sqlquery":{const r=ht(e.target,e.compose.nodes.length);if(typeof r=="string")return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify(Se({stop_after:e.stop_after,wheel:we(),engine_generation:se(),error_type:"ComposeRequestInvalid",code:"compose_request_invalid",message:r,target:{kind:"view",index:0},target_label:((t=e.compose.nodes[e.compose.nodes.length-1])==null?void 0:t.label)??""}))};const o=await hr(e.compose,e.measure_reports,e.stop_after,e.composition_id,r,e.dataset??null,e.remote_session??null);return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify(o)}}case"evaluate_snippet":return await ir(e);case"evaluate_library":case"run_tests":case"explain_patient":return await at(e)}}async function ir(e){var h;const t=e.snippet.trim();if(!t)return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify({schema:1,ok:!1,diagnostics:[{code:"input_error",message:"snippet must be a non-empty string"}]})};const r=(((h=t.match(/^[A-Za-z]+/))==null?void 0:h[0])??"").toLowerCase(),o=new Set(["define","valueset","codesystem","code","parameter","context","using","include"]),n=r==="library",s=o.has(r);let a,l,d=0;if(n)a=t,l=void 0;else if(s){const k=/^\s*define\b/m.exec(e.main.text),f=(k?e.main.text.slice(0,k.index):e.main.text).split(`
`).filter(O=>{var D;const P=(((D=O.match(/^\s*([A-Za-z]+)/))==null?void 0:D[1])??"").toLowerCase();if(!o.has(P))return!0;if(P==="using")return!/^\s*using\b/m.test(t);const y=O.match(/"([^"]+)"|^\s*[A-Za-z]+\s+([A-Za-z][\w-]*)/),L=(y==null?void 0:y[1])??(y==null?void 0:y[2]);return L?!new RegExp(`\\b${P}\\s+"${L}"|\\b${P}\\s+${L}\\b`).test(t):!0}).join(`
`);d=(f.match(/\n/g)??[]).length,a=`${f}${t}
`,l=void 0}else d=(e.main.text.match(/\n/g)??[]).length+(e.main.text.endsWith(`
`)?1:2),a=`${e.main.text}
define "__snippet__":
  (${t})
`,l={snippet:"__snippet__"};const p={...e.main,text:a},_=await at({...e,type:"evaluate_library",main:p,output_columns:l,emit_sql:!0});try{const k=JSON.parse(_.envelope);if(k.cql=a,d>0){const u=t.split(`
`).length;for(const b of k.diagnostics??[]){const f=b.location;f&&(f.start_line!=null&&f.start_line>=d&&(f.start_line=Math.min(f.start_line-d,u)),f.end_line!=null&&f.end_line>=d&&(f.end_line=Math.min(f.end_line-d,u)))}}return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify(k)}}catch{return{id:e.id,type:e.type,ok:!0,envelope:_.envelope}}}async function j(e,t,r){var n;if(t==="load_dataset"){const s=r.dataset;await $e(s);const a=((n=s.resources)==null?void 0:n.length)??0,l={};for(const p of s.resources??[]){const _=p.resourceType??"Unknown";l[_]=(l[_]??0)+1}const d=JSON.stringify({schema:1,ok:!0,resource_counts:l,total:a});return{id:e.id,type:t,ok:!0,envelope:d}}x.globals.set("_op_name",t),x.globals.set("__cleanroom_args",JSON.stringify(r));const o=x.runPython(`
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
`);return{id:e.id,type:t,ok:!0,envelope:o}}async function at(e){var d,p;const t=e.type==="explain_patient",r={libraries:e.libraries,main:e.main,audit_mode:t?"full":"population",patient_ids:t?[e.patient_id]:null,output_columns:e.output_columns??null,parameters:e.parameters??null};x.globals.set("__cleanroom_args",JSON.stringify(r)),x.globals.set("_op_name","translate_cql");const o=x.runPython(`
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
`),n=JSON.parse(o);if(!n.ok)return{id:e.id,type:e.type,ok:!0,envelope:o};const s=e.dataset;s&&((d=s.resources)!=null&&d.length||(p=s.valueset_resources)!=null&&p.length)&&await $e(s);const a={capability:e.type,library:e.main.name,sql:n.sql,column_types:n.column_types,tests:e.type==="run_tests"?e.tests:null,patient_id:e.type==="explain_patient"?e.patient_id:null,output_columns:e.output_columns??null,emit_sql:e.type==="evaluate_library"&&e.emit_sql===!0},l=await Ke(a);return{id:e.id,type:e.type,ok:!0,envelope:l}}let Qe=null;async function $e(e){var o;const t=JSON.stringify(e),r=[];for(const n of e.resources??[]){const s=typeof n.resourceType=="string"?n.resourceType:null,a=typeof n.id=="string"?n.id:null;if(a!==null&&!/^[A-Za-z0-9-.]{1,64}$/.test(a)){console.warn("[loadIntoDuckDB] excluded resource with invalid FHIR id:",JSON.stringify(a).slice(0,80),"resourceType:",s);continue}r.push({patient_ref:s==="Patient"?a:lr(n),resourceType:s??"",id:a,resource:JSON.stringify(n)})}if(await C(),Qe!==t){if(Qe=t,r.length){const n=["DELETE FROM resources",`
      INSERT INTO resources (patient_ref, resourceType, id, resource)
      SELECT patient_ref, resourceType, id, resource FROM (
        SELECT * FROM (VALUES ${r.map(s=>`(${Be(s.patient_ref)}, ${ge(s.resourceType)}, ${Be(s.id)}, ${ge(String(s.resource))})`).join(", ")})
      ) AS t(patient_ref, resourceType, id, resource)
      `];for(const s of n)try{await $(s)}catch(a){throw console.error("[loadIntoDuckDB] statement failed:",String(a),"| sql:",JSON.stringify(s.slice(0,300))),a}}if((o=e.valueset_resources)!=null&&o.length){const{valuesetToRows:n,seedValuesetCache:s}=await import("./valuesetBridge-CCgFbLYo.js"),{rows:a,warnings:l}=n(e.valueset_resources);for(const d of l)console.warn("[valuesetBridge]",d);await s(a,$)}}}function lr(e){const t=e.subject??e.patient;if(!t||typeof t!="object")return null;const r=t.reference;if(typeof r!="string")return null;const o=r.split("/").filter(Boolean);return o.length>=2&&o[o.length-2]==="Patient"?o[o.length-1]:null}function ge(e){return e===null?"NULL":`'${e.replace(/'/g,"''")}'`}function Be(e){return ge(e)}async function $(e){return(await Promise.resolve().then(function(){return Tt})).runRaw(e)}async function cr(e){await ke(),x.globals.set("__vd_json",JSON.stringify(e));const t=x.runPython(`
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
`);return JSON.parse(t)}const it=(e,t)=>{for(const[r,o]of Object.entries(t))x.globals.set(r,o);return x.runPython(e)},ur={async exec(e){await $(e)},async probeColumns(e){return(await $(e)).schema.fields.map(r=>r.name)},async query(e){const t=`SELECT * FROM (
${e.trim().replace(/;\s*$/,"")}
) AS _compose_capped LIMIT ${Zt+1}`,r=await $(t),o=r.schema.fields.map(s=>s.name),n=await r.toArray();return{columns:o,rows:n.map(s=>{const a={};for(const l of o)a[l]=s[l]===void 0?null:s[l];return JSON.parse(JSON.stringify(a,br))})}}};function we(){return`7f48633ee072‖${be}`}function pr(e){let t=0;for(let o=0;o<e.length;o+=1)t=Math.imul(t,31)+e.charCodeAt(o)>>>0;return`__cr_remote_${(e.split("/").pop()??"source").toLowerCase().replace(/[^a-z0-9]+/g,"_").replace(/^_+|_+$/g,"").slice(0,40)||"source"}_${t.toString(16)}`}async function dr(){if(W.size!==0){await C();for(const{table:e}of W.values())try{await $(`DROP TABLE IF EXISTS "${e.replace(/"/g,'""')}"`)}catch(t){console.warn(`[remote source] could not drop "${e}": ${t instanceof Error?t.message:String(t)}`)}W.clear()}}async function fr(e){return Q.has(e)?(Q.delete(e),await C(),await $(`DROP TABLE IF EXISTS "${e.replace(/"/g,'""')}"`),!0):!1}async function _r(){if(Q.size!==0){await C();for(const e of[...Q.keys()])try{await $(`DROP TABLE IF EXISTS "${e.replace(/"/g,'""')}"`)}catch(t){console.warn(`[session table] could not drop "${e}": ${t instanceof Error?t.message:String(t)}`)}Q.clear()}}async function mr(e){await C();const t=Q.get(e.label);if(t&&t.signature===e.signature)return{status:"reused",rows:t.rows};const r=e.label.replace(/"/g,'""');t||await $(`DROP VIEW IF EXISTS "${r}"`),await $(`CREATE OR REPLACE TABLE "${r}" AS ${e.sql}`);const o=await $(`SELECT count(*) AS n FROM "${r}"`),[n]=await o.toArray(),s=Number((n==null?void 0:n.n)??0);return Q.set(e.label,{signature:e.signature,rows:s}),{status:"held",rows:s}}async function yr(e){await C();const t=`${e.url}|${e.release}|${e.md5}`,r=W.get(t);if(r)return{table:r.table,status:"reused",rows:r.rows};const o=pr(e.url);await $(`CREATE OR REPLACE TABLE "${o.replace(/"/g,'""')}" AS SELECT * FROM read_parquet('${e.url.replace(/'/g,"''")}')`);const n=await $(`SELECT count(*) AS n FROM "${o.replace(/"/g,'""')}"`),[s]=await n.toArray(),a=Number((s==null?void 0:s.n)??e.row_count);return W.set(t,{table:o,rows:a}),{table:o,status:"materialised",rows:a}}async function hr(e,t,r,o,n,s=null,a=null){const l=e.nodes[n.index],d=l?l.label:`nodes[${n.index}]`,p=bt(l??{kind:"view"}),_=(v,T,I,R)=>Se({stop_after:r,wheel:we(),engine_generation:se(),error_type:v,code:T,message:I,reports:R,target:p,target_label:d}),h=Jt(e);if(h||!l)return _("ComposeDocumentInvalid","compose_invalid",h??`nodes[${n.index}] does not exist`);const k=$t(t);if(typeof k=="string")return _("ComposeRequestInvalid","compose_request_invalid",k);const u=Xt(e,l);if(!u.ok)return _("ComposeSourceMissing","compose_invalid",u.message);const b=u.tables,f=ot(l,e),O=u.readsReports,P=Object.values(b).includes(ve);if(O&&!k.provenance)return _("MeasureReportsMissing",er,tr,{missing:!0,stale:!1});await ke(),Me!==a&&(await dr(),await _r(),Me=a);const y=k.provenance,L=y?k.reports:[],D=await qt({stop_after:r,composition_id:o,target:p,document_labels:e.nodes.map(v=>v.label),library:Vt(l,e),deps:f,tables:b,cache:rr,wheelTag:we(),engine_generation:se(),planner:Ht(it),engine:ur,stage:async()=>{if(P&&(await C(),await $e(s??{resources:[]})),!O)return;if(await C(),await $(`CREATE OR REPLACE TEMP TABLE ${U} (resource JSON)`),L.length===0){await $(`INSERT INTO ${U} SELECT NULL WHERE false`);return}const v=150;for(let T=0;T<L.length;T+=v){const I=L.slice(T,T+v).map(R=>`('${JSON.stringify(R).replace(/'/g,"''")}')`).join(", ");await $(`INSERT INTO ${U} VALUES ${I}`)}},lintToDiagnostic:v=>({code:"unsupported_feature",severity:"warning",message:`${v.message} (line ${v.line}: ${v.excerpt})`,detail:`lint:${v.code}`,location:{start_line:v.line,start_column:0,end_line:v.line}}),remote:{declared:e.sources??[],materialise:yr},session_tables:{reusable:v=>!v.sql.includes(U)&&!nr.has(v.label),hold:mr,held:()=>[...Q.keys()],release:fr},target_name:d});return O&&y&&(D.reports={missing:!1,stale:y.stale,evaluated_at:y.evaluated_at}),D}function br(e,t){return typeof t=="bigint"?t.toString():t}async function gr(e,t){await C();const r=t.map(s=>`('${JSON.stringify(s).replace(/'/g,"''")}')`).join(", "),o=["CREATE OR REPLACE TEMP TABLE __cleanroom_flatten_src (resource JSON)",r?`INSERT INTO __cleanroom_flatten_src VALUES ${r}`:"INSERT INTO __cleanroom_flatten_src SELECT NULL WHERE false"],n={schema:1,ok:!0};try{for(const p of o)await $(p);const s=await $(e),a=s.schema.fields.map(p=>p.name),d=(await s.toArray()).map(p=>{const _={};for(const h of a)_[h]=p[h]===void 0?null:p[h];return _});n.sql=e,n.columns=a,n.rows=JSON.parse(JSON.stringify(d))}catch(s){n.ok=!1,n.diagnostics=[{code:"evaluation_error",severity:"error",message:String(s instanceof Error?s.message:s)}]}finally{try{await $("DROP TABLE IF EXISTS __cleanroom_flatten_src")}catch{}}return JSON.stringify(n)}async function wr(){if(qe)return{id:0,type:"boot",ok:!0};fe=null;const e=Date.now();try{const{loadPyodide:t}=await import(`${Ie}pyodide.mjs`);x=await t({indexURL:Ie}),await x.loadPackage(["micropip","duckdb","orjson","pyarrow"]);const r=new URL("./fhir4ds_v2-0.0.28-py3-none-any.whl?v=7f48633ee072",import.meta.url).href;x.globals.set("__wheel_url__",r),await x.runPythonAsync(`
import micropip, json

await micropip.install([
    "antlr4-python3-runtime>=4.10",
    "python-dateutil>=2.8",
])
await micropip.install(__wheel_url__, deps=False)
`),x.runPython(`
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
`),be=x.runPython("__wheel_version__");const o=Gt(it);return x.runPython(`
from fhir4ds import operations as _ops
_v = _ops.validate_resource({"resourceType": "Patient", "id": "boot-check"})
assert _v.valid is True, "validate_resource boot smoke failed"
_s = _ops.resource_schema("Patient")
assert _s.ok and any(f["name"] == "gender" for f in _s.fields), \\
    "resource_schema boot smoke failed"
_t = _ops.resource_schema_tree("Observation")
assert _t.ok and any(c["name"] == "valueQuantity" for c in _t.root["children"]), \\
    "resource_schema_tree boot smoke failed"
`),await C(),sr(),{id:0,type:"boot",ok:!0,wheelVersion:be,bootMs:Date.now()-e,capabilities:{compose:o}}}catch(t){fe=t instanceof Error?t.message:String(t);for(const r of H)r();return H.length=0,{id:0,type:"boot",ok:!1,error:fe}}}
