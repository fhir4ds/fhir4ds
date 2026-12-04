function z(e){return JSON.stringify(re(e))}function re(e){if(e===null||typeof e!="object")return e;if(Array.isArray(e))return e.map(re);const t=Object.create(null);for(const n of Object.keys(e).sort()){const s=e[n];s!==void 0&&(t[n]=re(s))}return t}function Z(e){return typeof e=="object"&&e!==null&&!Array.isArray(e)}function Fe(e){return Z(e)&&e.resourceType!=="Library"&&"select"in e&&"resource"in e}function Ue(e){return Z(e)&&e.resourceType==="Library"}function ke(e,t,n,s,r){if(t===void 0)return{ok:!1,reason:`no dependency supplied for ${String(e.resource)}`};if(Fe(t)){const o=s[String(e.resource)];return typeof o!="string"?{ok:!1,reason:`no source table mapped for ${String(e.resource)}`}:{ok:!0,key:z(["vd",e.label,e.resource,o,t])}}if(Ue(t)){if(r.includes(String(e.resource)))return{ok:!1,reason:`dependency walk revisited ${String(e.resource)}`};const o=t.relatedArtifact??[];if(!Array.isArray(o))return{ok:!1,reason:`relatedArtifact of ${String(e.resource)} is not an array`};const i=[];for(const a of o){if(!Z(a)||typeof a.label!="string"||typeof a.resource!="string")return{ok:!1,reason:`a relatedArtifact of ${String(e.resource)} has no label/resource`};const d=ke(a,n[a.resource],n,s,[...r,String(e.resource)]);if(!d.ok)return d;i.push(d.key)}return{ok:!0,key:z(["sv",e.label,e.resource,t,i])}}return{ok:!1,reason:`unrecognised dependency shape for ${String(e.resource)}`}}function Ke(e,t,n,s){const r=e.parameter;if(Array.isArray(r)&&r.length>0)return{ok:!1,reason:"the Library declares parameters"};const o=e.relatedArtifact??[];if(!Array.isArray(o))return{ok:!1,reason:"relatedArtifact is not an array"};const i=new Set,a=[];for(const f of o){if(!Z(f)||typeof f.label!="string"||typeof f.resource!="string")return{ok:!1,reason:"a relatedArtifact has no label/resource"};if(i.has(f.label))return{ok:!1,reason:`two relatedArtifact entries share the label ${f.label}`};i.add(f.label);const y=ke(f,t[f.resource],t,n,[]);if(!y.ok)return y;a.push(s+z(["block",y.key]))}const{relatedArtifact:d,...c}=e;return{ok:!0,blockKeys:a,queryKey:s+z(["query",c])}}const ze=64;class Ye{constructor(t=ze){this.bound=t,this.namespace=null,this.entries=new Map,this.engineMap=new Map}bind(t){this.namespace!==t&&(this.namespace=t,this.entries.clear(),this.engineMap.clear())}currentNamespace(){return this.namespace}get size(){return this.entries.size}getBlock(t){const n=this.touch(t);return n&&"views"in n?n:void 0}putBlock(t,n){this.put(t,{key:t,views:ee(n)})}getQuery(t){const n=this.touch(t);return n&&"sql"in n?n:void 0}putQuery(t){this.put(t.key,{key:t.key,sql:t.sql,lint:ee(t.lint)})}touch(t){const n=this.entries.get(t);if(n)return this.entries.delete(t),this.entries.set(t,n),ee(n)}put(t,n){for(this.entries.delete(t),this.entries.set(t,n);this.entries.size>this.bound;){const s=this.entries.keys().next();if(s.done)return;this.entries.delete(s.value)}}engineGet(t,n){var s;return(s=this.engineMap.get(t))==null?void 0:s.get(he(n))}engineSet(t,n){const s=this.engineMap.get(t)??new Map;for(const[r,o]of s)o.createSql!==n.createSql&&s.delete(r);s.set(he(n.blockKey),{...n}),this.engineMap.set(t,s)}engineDelete(t){this.engineMap.delete(t)}*engineEntries(){for(const[t,n]of this.engineMap)for(const s of n.values())yield[t,s]}}function he(e){return e??"\0uncacheable"}function ee(e){return JSON.parse(JSON.stringify(e))}const xe={kind:"sqlquery"};function He(e,t){const n=i=>`target must be {kind: "sqlquery"} or {kind: "view", index} with index an integer in 0..${t-1} (the document has ${t} view(s)) — ${i}.`,s=JSON.stringify(e)??String(e);if(typeof e!="object"||e===null||Array.isArray(e))return n(`got ${s}`);const{kind:r,index:o}=e;return r==="sqlquery"?{kind:"sqlquery"}:r!=="view"?n(`kind must be "sqlquery" or "view"; got ${JSON.stringify(r)??String(r)}`):typeof o!="number"||!Number.isInteger(o)?n(`index must be an integer; got ${JSON.stringify(o)??String(o)}`):o<0||o>=t?n(`index ${o} is outside 0..${t-1}`):{kind:"view",index:o}}function We(e,t){const n=i=>`target must be {kind: "node", index} with index an integer in 0..${t-1} (the workspace has ${t} Views and Queries) — ${i}.`,s=JSON.stringify(e)??String(e);if(typeof e!="object"||e===null||Array.isArray(e))return n(`got ${s}`);const{kind:r,index:o}=e;return r!=="node"?n(`kind must be "node"; got ${JSON.stringify(r)??String(r)}`):typeof o!="number"||!Number.isInteger(o)?n(`index must be an integer; got ${JSON.stringify(o)??String(o)}`):o<0||o>=t?n(`index ${o} is outside 0..${t-1}`):{kind:"node",index:o}}function Ge(e){return e.kind==="view"?{kind:"view",index:0}:{kind:"sqlquery"}}function Ze(e,t){return e.kind==="sqlquery"?"SQLQuery":t(e.index)}function be(e,t){return e?{...e}:{code:"evaluation_error",message:t}}function Xe(e,t){return typeof e=="object"&&e!==null&&"diagnostic"in e&&"error_type"in e?e:{error_type:t,diagnostic:{code:"evaluation_error",message:e instanceof Error?e.message:String(e)}}}function M(e){return e instanceof Error?e.message:String(e)}async function et(e){var me,ye;const{stop_after:t,composition_id:n,library:s,deps:r,tables:o,cache:i,planner:a}=e,d=Array.isArray(s.relatedArtifact)?s.relatedArtifact:[],c=He(e.target??xe,d.length);if(typeof c=="string")return ce({stop_after:t,wheel:e.wheelTag,engine_generation:e.engine_generation,error_type:"ComposeRequestInvalid",code:"compose_request_invalid",message:c});const f=c,y=Ze(f,u=>{var l;return String((l=d[u])==null?void 0:l.label)}),w=`${e.wheelTag}‖${e.engine_generation}`;i.bind(w);const p={schema:1,ok:!0,stop_after:t,steps:{generate:{status:"not_run",views:[],sql:null,lint:[],reused:[],regenerated:[],query_reused:!1,failed:null},create:{status:"not_run",created:[],reused:[],created_labels:[],dropped:[],create_statements:0,failed:null},execute:{status:"not_run",target:f,target_label:f.kind==="view"?String((me=d[f.index])==null?void 0:me.label):"SQLQuery"}},cache:{first_run:!0,mode:"full",planner_calls:0,wheel:e.wheelTag,engine_generation:e.engine_generation},diagnostics:[]},{generate:h,create:_,execute:O}=p.steps,x={library:s,deps:r,tables:o};let b=[],N,g,L=[];const A=Ke(s,r,o,w),C=d.map(u=>String(u==null?void 0:u.label)),j=f.kind==="view"?f:null;try{if(j){N="",g=[];const u=C[j.index];if(A.ok){const l=A.blockKeys[j.index];let m=i.getBlock(l);if(m)p.cache.mode="all-cached",h.reused=[u];else{const S=await a.parts([j.index],x);p.cache.planner_calls+=1,i.putBlock(l,S.views),m=i.getBlock(l),p.cache.mode="full",h.regenerated=[u]}b=m.views.map(S=>({view:S,blockKey:l})),p.cache.first_run=h.regenerated.length>0}else{p.cache.mode="uncacheable",p.cache.first_run=!0,h.regenerated=[u];const l=await a.parts([j.index],x);p.cache.planner_calls+=1,b=l.views.map(m=>({view:m,blockKey:null}))}if(b.filter(({view:l})=>l.label===u).length!==1)throw new Error(`the planner's block for "${u}" does not hold exactly one view of that label`)}else if(A.ok){const u=A.blockKeys.map(q=>i.getBlock(q)),l=i.getQuery(A.queryKey),m=u.map((q,E)=>q===void 0?E:-1).filter(q=>q>=0);let S=null;if(m.length>0||!l){const q=[...m];l||q.push("query"),S=await a.parts(q,x),p.cache.planner_calls+=1;const E=m.map($=>({key:A.blockKeys[$],views:[]})),k=new Map(m.map(($,X)=>[$,E[X]]));for(const $ of S.views)k.get($.root_index).views.push($);for(const $ of E)i.putBlock($.key,$.views);!l&&S.sql!==void 0&&i.putQuery({key:A.queryKey,sql:S.sql,lint:S.lint??[]})}b=A.blockKeys.flatMap(q=>{var E;return(((E=i.getBlock(q))==null?void 0:E.views)??[]).map(k=>({view:k,blockKey:q}))});const P=i.getQuery(A.queryKey);N=P.sql,g=P.lint,h.reused=C.filter((q,E)=>u[E]!==void 0),h.regenerated=C.filter((q,E)=>u[E]===void 0),h.query_reused=l!==void 0,p.cache.mode=S===null?"all-cached":h.reused.length===0?"full":"partial",p.cache.first_run=h.reused.length===0&&!h.query_reused}else{p.cache.mode="uncacheable",p.cache.first_run=!0,h.regenerated=C;const u=await a.full(x);p.cache.planner_calls+=1,b=u.views.map(l=>({view:l,blockKey:null})),N=u.sql,g=u.lint}}catch(u){const l=Xe(u,"PlannerFailure");return h.status="failed",h.failed={error_type:l.error_type},p.ok=!1,p.diagnostics.push(be(l.diagnostic,"the planner failed")),p}h.status="ok",h.views=b.map(({view:u})=>({label:u.label,resource:u.resource,create_sql:u.create_sql}));const fe=j?b.find(({view:u})=>u.label===y).view.sql:N;if(h.sql=j?null:N,h.lint=j?[]:g.map(e.lintToDiagnostic),p.diagnostics.push(...h.lint),L=b.map(({view:u})=>u.label),p.sql=[...b.map(({view:u})=>u.create_sql),fe].join(`;

`),t==="generate")return p;const J=e.engine;if(!J)throw new Error(`stop_after "${t}" needs an engine`);try{await((ye=e.stage)==null?void 0:ye.call(e))}catch(u){return _.status="failed",_.failed={label:null,resource:null,error_type:"StagingError"},p.ok=!1,p.diagnostics.push({code:"evaluation_error",severity:"error",message:M(u)}),p}if(!j){const u=new Set([...L,...e.document_labels??[]]),l=new Set;for(const[m,S]of i.engineEntries())if(!(S.compositionId!==n||u.has(m)||l.has(m))){l.add(m);try{await J.exec(S.dropSql),i.engineDelete(m),_.dropped.push(m)}catch(P){p.diagnostics.push({code:"compose_retired_view",severity:"warning",message:`Could not drop the retired view "${m}" (${M(P)}); it will be retried on the next run.`})}}}_.status="ok";const _e=u=>[...i.engineEntries()].filter(([l,m])=>l===u&&m.compositionId===n);for(const[u,{view:l,blockKey:m}]of b.entries()){const S=i.engineGet(l.label,m);if(S&&m!==null&&S.createSql===l.create_sql)try{_.created.push({label:l.label,columns:await J.probeColumns(l.columns_sql)}),_.reused.includes(l.label)||_.reused.push(l.label);continue}catch{}try{await J.exec(l.create_sql);const P=await J.probeColumns(l.columns_sql);i.engineSet(l.label,{blockKey:m,compositionId:n,dropSql:l.drop_sql,createSql:l.create_sql}),_.created.push({label:l.label,columns:P}),_.created_labels.push(l.label),_.create_statements+=1}catch(P){const q=new Set([l.label]);for(const k of b.slice(u+1))_e(k.view.label).some(([,$])=>$.createSql!==k.view.create_sql)&&q.add(k.view.label);for(const k of q){const $=_e(k);if($.length===0)continue;const X=l.label===k?l.drop_sql:$[0][1].dropSql;try{await J.exec(X),i.engineDelete(k),p.diagnostics.push({code:"compose_stale_view_removed",severity:"warning",message:k===l.label?`The view "${k}" could not be re-created; its previous definition was dropped so nothing stale answers under that name.`:`The view "${k}" could not be re-created after "${l.label}" failed; its previous definition was dropped so nothing stale answers under that name.`})}catch(Ve){p.diagnostics.push({code:"compose_stale_view_removed",severity:"warning",message:`The view "${k}" could not be re-created, and its PREVIOUS definition could not be dropped either (${M(Ve)}); it may still answer under that name.`})}}const E=await a.wrapCreateFailure(l.label,l.resource,M(P));return _.status="failed",_.failed={label:l.label,resource:l.resource,error_type:E.error_type},p.ok=!1,p.diagnostics.push(be(E.diagnostic,"the view could not be created")),p}}if(t==="create")return p;try{const u=await J.query(fe);O.status="ok",O.target=f,O.target_label=y,O.columns=u.columns,O.row_count=u.rows.length,u.truncated&&(O.truncated=!0,p.diagnostics.push({code:"compose_result_truncated",severity:"warning",message:`Showing the first ${u.rows.length} rows; the result is larger.`})),p.columns=u.columns,p.rows=u.rows}catch(u){O.status="failed",p.ok=!1;const l=tt(e.remote_reads??{},[...L,y]);p.diagnostics.push({code:l.length>0?"compose_remote_read_failed":"evaluation_error",severity:"error",message:(l.length>0?`${l.map(m=>`"${m.label}" reads ${m.urls.join(", ")}`).join("; ")} — that file could not be read (is the server reachable, and is this page's origin allowed?). `:"")+M(u)})}return p}function tt(e,t){const n=[];for(const s of t){const r=e[s];!r||r.length===0||n.some(o=>o.label===s)||n.push({label:s,urls:r})}return n}function ce(e){const t=e.target??xe;return{schema:1,ok:!1,stop_after:e.stop_after,steps:{generate:{status:"failed",views:[],sql:null,lint:[],reused:[],regenerated:[],query_reused:!1,failed:{error_type:e.error_type}},create:{status:"not_run",created:[],reused:[],created_labels:[],dropped:[],create_statements:0,failed:null},execute:{status:"not_run",target:t,target_label:e.target_label??"SQLQuery"}},cache:{first_run:!0,mode:"uncacheable",planner_calls:0,wheel:e.wheel,engine_generation:e.engine_generation},...e.reports?{reports:e.reports}:{},diagnostics:[{code:e.code,severity:"error",message:e.message}]}}function rt(e){const t=o=>`measure_reports must be { reports, provenance }: the session's MeasureReports (reports, an array) with where they came from (provenance { evaluated_at, stale }), or both null when the measure was never evaluated — ${o}.`,n=JSON.stringify(e)??String(e);if(typeof e!="object"||e===null||Array.isArray(e))return t(`got ${n}`);const{reports:s,provenance:r}=e;return r===null?s!==null?t("provenance is null but reports is not (reports without an evaluation are not the session's)"):{reports:null,provenance:null}:typeof r!="object"||Array.isArray(r)||typeof r.evaluated_at!="string"||typeof r.stale!="boolean"?t(`provenance must be { evaluated_at, stale } or null; got ${JSON.stringify(r)??String(r)}`):Array.isArray(s)?{reports:s,provenance:r}:t("provenance is present but reports is not an array (the evaluation's reports are missing)")}let Y=null,F=null,Ee=0;function H(){return Ee}async function D(){Y||(F||(F=(async()=>{const{createDuckDBConnection:e}=await import("./duckdb-wasm-pbYOKADz.js"),{conn:t}=await e();await t.query(`
        CREATE TABLE IF NOT EXISTS resources (
          patient_ref VARCHAR,
          resourceType VARCHAR,
          id VARCHAR,
          resource JSON
        )
      `),Y={conn:t},Ee+=1})().catch(e=>{throw F=null,e})),await F)}async function nt(e){return await D(),Y.conn.query(e)}function Q(e,t){if(e==null)return null;const n=typeof e;if(n==="bigint")return t!==void 0&&t>0?Number(e)/Math.pow(10,t):Number(e);if(n==="number"||n==="boolean"||n==="string")return e;if(Array.isArray(e))return e.map(s=>Q(s));if(n==="object"){if(typeof e.toArray=="function")return Q(e.toArray());const s=String(e);if(/^-?\d+(?:\.\d+)?$/.test(s)){const o=Number(s);return t!==void 0&&t>0?o/Math.pow(10,t):o}const r={};for(const[o,i]of Object.entries(e))typeof i!="function"&&(r[o]=Q(i));return r}return String(e)}function ot(e){var r;const t=e.schema.fields.map(o=>o.name),n={};for(const o of e.schema.fields)n[o.name]=o.type.typeId===7?o.scale??((r=o.type)==null?void 0:r.scale)??0:void 0;const s=[];if(typeof e.toArray=="function"){for(const o of e.toArray()){const i={};for(const a of t)i[a]=Q(o[a],n[a]);s.push(i)}return{columns:t,rows:s}}throw new Error("duckdb-wasm result exposes neither toArray nor columns")}async function $e(e){await D();const t=Date.now();let n;try{n=await Y.conn.query(e.sql)}catch(i){const a=i instanceof Error?i.message:String(i);return console.error("[executor] SQL failed:",a,"| sql length:",e.sql.length,"| head:",JSON.stringify(e.sql.slice(0,200)),"| tail:",JSON.stringify(e.sql.slice(-120))),JSON.stringify({schema:1,ok:!1,diagnostics:[{code:"evaluation_error",severity:"error",message:a,detail:"duckdb-wasm execution"}]})}const s={evaluate:Date.now()-t},{columns:r,rows:o}=ot(n);if(e.capability==="evaluate_library"){const i={schema:1,ok:!0,patient_count:o.length,columns:r,rows:o,column_types:Ae(e.column_types,r,e.output_columns??null),timing_ms:{evaluate:s.evaluate}};return e.emit_sql&&(i.sql=e.sql),JSON.stringify(i)}if(e.capability==="run_tests")return JSON.stringify(Oe(o,r,e));if(e.capability==="explain_patient")return JSON.stringify(Ne(o,r,e));throw new Error(`unknown execution capability: ${e.capability}`)}function Ae(e,t,n){const s={};for(const r of t){if(r==="patient_id")continue;const o=(n==null?void 0:n[r])??r;s[r]=e[o]??"Any"}return s}function Te(e,t,n){const s=t.population??t.define??"";if(s in e)return e[s];for(const[r,o]of Object.entries(n??{}))if(o===s)return e[r];return null}function Oe(e,t,n){var d;const s=new Map;for(const c of e){const f=String(c.patient_id??"");s.set(f,c)}const r=[];let o=0;const i=((d=n.tests)==null?void 0:d.cases)??[];for(const c of i){const f=s.get(c.patient);if(!f){r.push({patient:c.patient,target:c.population??c.define??"",expected:c.expect,actual:null,reason:"unknown patient: not present in evaluation results"});continue}const y=Te(f,c,n.output_columns??null);if(y==null){r.push({patient:c.patient,target:c.population??c.define??"",expected:c.expect,actual:null,reason:`unknown population/define column: '${c.population??c.define}'`});continue}const w=!!y;w!==c.expect?r.push({patient:c.patient,target:c.population??c.define??"",expected:c.expect,actual:w,reason:null}):o+=1}const a={};for(const c of t)c!=="patient_id"&&(a[c]=e.filter(f=>f[c]===!0).length);return{schema:1,ok:!0,passed:r.length===0,library:n.library??"",patients_evaluated:e.length,summary:a,tests:{total:i.length,passed:o,failed:r.length,failures:r},timing_ms:{}}}function ne(e){if(!Array.isArray(e))return e;const[t,n,s,r,o,i]=e;return{target:t,attribute:n,value:s,operator:r,threshold:o,trace:Array.isArray(i)?i:[]}}function Ne(e,t,n){if(!e.length)return{schema:1,ok:!1,diagnostics:[{code:"not_found",severity:"error",message:`patient '${n.patient_id}' not present in evaluation results`}],patient_id:n.patient_id??"",populations:{},definitions:[]};const s=e[0],r={},o={};for(const i of t){if(i==="patient_id")continue;const a=s[i];if(typeof a=="boolean")r[i]=a;else if(a&&typeof a=="object"&&"result"in a){const d=a;r[i]=!!d.result,o[i]=Array.isArray(d.evidence)?d.evidence.map(ne):[]}else if(Array.isArray(a)&&a.length===2){r[i]=!!a[0];const d=a[1];o[i]=Array.isArray(d)?d.map(ne):[]}}return{schema:1,ok:!0,patient_id:n.patient_id??"",populations:r,definitions:Object.entries(o).map(([i,a])=>({column:i,result:r[i]??null,evidence:a}))}}var st=Object.freeze({__proto__:null,buildEvidenceEnvelope:Ne,buildVerifyEnvelope:Oe,caseValue:Te,engineGeneration:H,initDuckDB:D,jsonSafe:Q,mapColumnTypes:Ae,namedEvidence:ne,runRaw:nt,runSqlOnDuckDB:$e});const it=/^https:\/\/[^\s'"]+$/,at=/^[0-9a-f]{32}$/;function lt(e,t,n){if(!oe(e))return`${t} must be an object.`;if(typeof e.url!="string"||!it.test(e.url))return`${t}.url must be an HTTPS file URL.`;if(typeof e.release!="string"||e.release.trim()==="")return`${t}.release must be a non-empty string.`;if(typeof e.md5!="string"||!at.test(e.md5))return`${t}.md5 must be 32 lowercase hex digits.`;for(const r of["row_count","size_bytes"]){const o=e[r];if(typeof o!="number"||!Number.isSafeInteger(o)||o<=0)return`${t}.${r} must be a positive integer.`}if(!Array.isArray(e.used_by)||e.used_by.length===0)return`${t}.used_by must list the labels of the nodes that read the file.`;const s=new Set(n.nodes.map(r=>r.label));for(const r of e.used_by)if(typeof r!="string"||!s.has(r))return`${t}.used_by names "${String(r)}", which is not a View or Query of this workspace.`;return null}const Re="http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery",ct="http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLView",Le="sql-query",ut="sql-view",pt="http://hl7.org/fhir/uv/sql-on-fhir/CodeSystem/LibraryTypesCodes",dt="application/sql;dialect=duckdb",ft={library:"https://example.org/SQL/"},_t=/^[A-Za-z][A-Za-z0-9_]*$/;function W(e){return e.kind==="query"}function B(e){return e.kind==="view"}function oe(e){return typeof e=="object"&&e!==null&&!Array.isArray(e)}function mt(e){return typeof e!="string"||e===""?"A label is required — it is the table name the SQL references.":_t.test(e)?null:"A label starts with a letter and continues with letters, digits or underscores (it is a table name in SQL)."}function yt(e){const t=e%10===1&&e!==11?"st":e%10===2&&e!==12?"nd":e%10===3&&e!==13?"rd":"th";return`${e}${t}`}function U(e,t){return`the ${yt(e+1)} View or Query ("${String((t==null?void 0:t.label)??"")}")`}function ht(e){const t=new Map,n=new Map;for(const[s,r]of e.nodes.entries()){if(!oe(r))return`${U(s,r).replace(/ \("[^"]*"\)$/,"")} must be an object.`;const o=U(s,r),i=mt(r.label);if(i)return`${o}.label: ${i}`;if(typeof r.resource!="string"||r.resource.trim()==="")return`${o}.resource must be a non-empty canonical URL identifying the node.`;const a=t.get(r.label);if(a!==void 0)return`${U(a,e.nodes[a])} and ${o} share the label "${r.label}"; each View and Query needs its own (a label is a table name, and two editors would write one table).`;t.set(r.label,s);const d=n.get(r.resource);if(d!==void 0)return`${U(d,e.nodes[d])} and ${o} share the canonical ${JSON.stringify(r.resource)}; each View and Query needs its own (it is what the Library depends on and what the dependency map is keyed by).`;if(n.set(r.resource,s),r.kind==="query"){if(typeof r.sql!="string"||r.sql.trim()==="")return`${o}.sql must be a non-empty SQL body.`;if(!Array.isArray(r.dependsOn)||!r.dependsOn.every(c=>typeof c=="string"&&c!==""))return`${o}.dependsOn must be an array of labels of other nodes in this composition.`}else if(r.kind==="view"){if(!oe(r.viewDefinition))return`${o}.viewDefinition must be a ViewDefinition object.`}else return`${o}.kind must be "view" or "query" (got ${JSON.stringify(r.kind)}).`;if(r.source!==void 0&&r.source!=="dataset"&&r.source!=="measureReports")return`${o}.source must be "dataset" or "measureReports" (got ${JSON.stringify(r.source)}).`}if(e.sources!==void 0){if(!Array.isArray(e.sources))return"sources must be an array of the files this composition reads beyond its resources.";for(const[s,r]of e.sources.entries()){const o=lt(r,`sources[${s}]`,e);if(o)return o}}return null}function G(e,t){return e.split(/[^A-Za-z0-9]+/).filter(Boolean).map((r,o)=>o===0?r.charAt(0).toLowerCase()+r.slice(1):r.charAt(0).toUpperCase()+r.slice(1)).join("").slice(0,60)||t}function se(e){return e.name.trim().toLowerCase().replace(/[^a-z0-9]+/g,"-").replace(/^-+|-+$/g,"").slice(0,60)||"sqlquery-composition"}function je(e){return G(e.name.trim(),"SqlqueryComposition")}function I(e){return e.replace(/[^A-Za-z0-9]+/g,"-").replace(/^-+|-+$/g,"").toLowerCase()}function bt(e){const t=new TextEncoder().encode(e);let n="";for(const s of t)n+=String.fromCharCode(s);return btoa(n)}function Ce(e){const t={resourceType:"Library",id:e.id,url:e.url,name:e.name,status:"active",type:{coding:[{system:pt,code:e.typeCode}]},meta:{profile:[e.profile]},content:[{contentType:dt,data:bt(e.sql)}]};return e.title!==void 0&&(t.title=e.title),e.description!==void 0&&(t.description=e.description),t}function Pe(e,t){var n;return{type:"depends-on",label:e,resource:((n=Je(t,e))==null?void 0:n.resource)??e}}function De(e,t,n){const s=n==="entry";return{...Ce({id:(s?`${I(se(t))}-${I(e.label)}`:I(e.label)||"sqlview").slice(0,64),url:e.resource,name:s?G(`${je(t)} ${e.label}`,"SqlqueryComposition"):G(e.label,"SqlView"),...s?{title:`${t.name} · ${e.label}`}:{},...s&&t.description?{description:t.description}:{},profile:s?Re:ct,typeCode:s?Le:ut,sql:e.sql}),relatedArtifact:e.dependsOn.map(r=>Pe(r,t))}}const gt="https://sql-on-fhir.org/ig/StructureDefinition/ViewDefinition";function ge(e){return{...e.viewDefinition,url:e.resource,resourceType:gt}}function Je(e,t){return e.nodes.find(n=>n.label===t)}function wt(e,t){const n=[],s=new Set([e.label]),r=o=>{if(W(o))for(const i of o.dependsOn){if(s.has(i))continue;const a=Je(t,i);a&&(s.add(i),r(a),n.push(a))}};return r(e),{dependencies:n,queries:n.filter(W),views:n.filter(B)}}function vt(e,t){return W(e)?De(e,t,"entry"):{...Ce({id:`${I(se(t))}-${I(e.label)}`.slice(0,64),url:`${ft.library}${I(se(t))}-${I(e.label)}`.slice(0,64),name:G(`${je(t)} ${e.label}`,"SqlqueryComposition"),profile:Re,typeCode:Le,sql:`SELECT * FROM "${e.label}"`}),relatedArtifact:[Pe(e.label,t)]}}function Ie(e,t){const n={};if(B(e))return n[e.resource]=ge(e),n;for(const s of wt(e,t).dependencies)n[s.resource]=W(s)?De(s,t,"dependency"):ge(s);return n}function St(){let e=Promise.resolve(),t=0;return Object.defineProperty(s=>{t+=1;const r=e.then(()=>s()),o=()=>{t-=1};return e=r.then(o,o),r},"pending",{get:()=>t})}const qt=`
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
`,kt=`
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
`,xt=`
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
`,Et=`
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
`;function we(e){return{__lib_json:JSON.stringify(e.library),__deps_json:JSON.stringify(e.deps),__tables_json:JSON.stringify(e.tables)}}function $t(e){const t=(n,s)=>{let r;try{r=JSON.parse(e(n,s))}catch(i){return Promise.reject({error_type:"PlannerUnavailable",diagnostic:{code:"evaluation_error",message:String(i instanceof Error?i.message:i)}})}const o=r;return o.ok?Promise.resolve(o.plan):Promise.reject({error_type:String(o.error_type),diagnostic:o.diagnostic})};return{parts:(n,s)=>t(qt,{...we(s),__parts_json:JSON.stringify(n)}),full:n=>t(kt,we(n)),wrapCreateFailure:async(n,s,r)=>JSON.parse(e(xt,{__label:n,__resource:s,__message:r}))}}function At(e){try{return JSON.parse(e(Et,{}))}catch(t){return{ok:!1,reason:String(t instanceof Error?t.message:t),version:null}}}const Me="resources",Tt=5e3,K="__cleanroom_compose_reports";function Ot(e,t){const n={};for(const[r,o]of e.nodes.entries())if(B(o)&&o.source===void 0)return{ok:!1,message:`nodes[${r}] ("${o.label}") must say which table it reads: source "dataset" (the loaded resources) or "measureReports" (the CQL output).`};const s=t?Ie(t,e):{};for(const r of Object.keys(s)){const o=e.nodes.find(i=>i.resource===r);o&&B(o)&&(n[r]=o.source==="measureReports"?K:Me)}return{ok:!0,tables:n,readsReports:e.nodes.some(r=>B(r)&&r.source==="measureReports")}}const Nt="measure_reports_missing",Rt="This View reads the CQL's MeasureReports, and this session has none yet — evaluate the measure (Run All in the CQL editor) and it runs by itself.",ve="https://cdn.jsdelivr.net/pyodide/v0.27.7/full/";let v=null,ue=!1,ie="";const Lt=new Ye;let te=null;const V=[];function jt(){ue=!0;for(const e of V)e();V.length=0}async function pe(){ue||await new Promise(e=>V.push(e))}const Ct=St(),Se=async e=>{try{const t=await Pt(e);self.postMessage(t)}catch(t){self.postMessage({id:e.id,type:e.type,ok:!1,error:t instanceof Error?t.message:String(t)})}};self.onmessage=e=>{const t=e.data;if(t.type==="compose_sqlquery"){Ct(()=>Se(t));return}Se(t)};async function Pt(e){var t;switch(e.type){case"boot":return Ft();default:await pe()}switch(e.type){case"parse_cql":return T(e,"parse_cql",{text:e.text,include_ast:e.include_ast===!0});case"compare_evidence":return T(e,"compare_evidence",{baseline:e.baseline,current:e.current,output_columns:e.output_columns??null});case"translate_cql":return T(e,"translate_cql",{libraries:e.libraries,main:e.main,audit_mode:e.audit_mode??"none",patient_ids:e.patient_ids??null});case"fhirpath_eval":return T(e,"fhirpath_eval",{path:e.path,resource:e.resource});case"validate_resource":return T(e,"validate_resource",{resource:e.resource});case"resource_schema":return T(e,"resource_schema",{resource_type:e.resource_type});case"resource_schema_tree":return T(e,"resource_schema_tree",{resource_type:e.resource_type,depth:e.depth??null});case"load_dataset":return T(e,"load_dataset",{dataset:e.dataset});case"measure_from_definitions":return T(e,"measure_from_definitions",{libraries:e.libraries,main:e.main,mapping:e.mapping??null,library_urls:e.library_urls??null});case"dependency_closure":return T(e,"dependency_closure",{libraries:e.libraries,main:e.main});case"measure_population_map":return T(e,"measure_population_map",{measure:e.measure});case"measure_report_from_rows":return T(e,"measure_report_from_rows",{measure:e.measure,rows:e.rows,columns:e.columns,period_start:e.period_start??null,period_end:e.period_end??null});case"rows_from_measure_reports":return T(e,"rows_from_measure_reports",{reports:e.reports,population_codes:e.population_codes??null});case"flatten_view":{const n=await It(e.view_definition);if(!n.ok)return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify({schema:1,ok:!1,diagnostics:n.diagnostics})};const s=await Vt(n.sql,e.resources);return{id:e.id,type:e.type,ok:!0,envelope:s}}case"compose_sqlquery":{const n=We(e.target,e.compose.nodes.length);if(typeof n=="string")return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify(ce({stop_after:e.stop_after,wheel:le(),engine_generation:H(),error_type:"ComposeRequestInvalid",code:"compose_request_invalid",message:n,target:{kind:"view",index:0},target_label:((t=e.compose.nodes[e.compose.nodes.length-1])==null?void 0:t.label)??""}))};const s=await Qt(e.compose,e.measure_reports,e.stop_after,e.composition_id,n,e.dataset??null);return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify(s)}}case"evaluate_snippet":return await Dt(e);case"evaluate_library":case"run_tests":case"explain_patient":return await Qe(e)}}async function Dt(e){var y;const t=e.snippet.trim();if(!t)return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify({schema:1,ok:!1,diagnostics:[{code:"input_error",message:"snippet must be a non-empty string"}]})};const n=(((y=t.match(/^[A-Za-z]+/))==null?void 0:y[0])??"").toLowerCase(),s=new Set(["define","valueset","codesystem","code","parameter","context","using","include"]),r=n==="library",o=s.has(n);let i,a,d=0;if(r)i=t,a=void 0;else if(o){const w=/^\s*define\b/m.exec(e.main.text),_=(w?e.main.text.slice(0,w.index):e.main.text).split(`
`).filter(O=>{var g;const x=(((g=O.match(/^\s*([A-Za-z]+)/))==null?void 0:g[1])??"").toLowerCase();if(!s.has(x))return!0;if(x==="using")return!/^\s*using\b/m.test(t);const b=O.match(/"([^"]+)"|^\s*[A-Za-z]+\s+([A-Za-z][\w-]*)/),N=(b==null?void 0:b[1])??(b==null?void 0:b[2]);return N?!new RegExp(`\\b${x}\\s+"${N}"|\\b${x}\\s+${N}\\b`).test(t):!0}).join(`
`);d=(_.match(/\n/g)??[]).length,i=`${_}${t}
`,a=void 0}else d=(e.main.text.match(/\n/g)??[]).length+(e.main.text.endsWith(`
`)?1:2),i=`${e.main.text}
define "__snippet__":
  (${t})
`,a={snippet:"__snippet__"};const c={...e.main,text:i},f=await Qe({...e,type:"evaluate_library",main:c,output_columns:a,emit_sql:!0});try{const w=JSON.parse(f.envelope);if(w.cql=i,d>0){const p=t.split(`
`).length;for(const h of w.diagnostics??[]){const _=h.location;_&&(_.start_line!=null&&_.start_line>=d&&(_.start_line=Math.min(_.start_line-d,p)),_.end_line!=null&&_.end_line>=d&&(_.end_line=Math.min(_.end_line-d,p)))}}return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify(w)}}catch{return{id:e.id,type:e.type,ok:!0,envelope:f.envelope}}}async function T(e,t,n){var r;if(t==="load_dataset"){const o=n.dataset;await de(o);const i=((r=o.resources)==null?void 0:r.length)??0,a={};for(const c of o.resources??[]){const f=c.resourceType??"Unknown";a[f]=(a[f]??0)+1}const d=JSON.stringify({schema:1,ok:!0,resource_counts:a,total:i});return{id:e.id,type:t,ok:!0,envelope:d}}v.globals.set("_op_name",t),v.globals.set("__cleanroom_args",JSON.stringify(n));const s=v.runPython(`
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
`);return{id:e.id,type:t,ok:!0,envelope:s}}async function Qe(e){var d,c;const t=e.type==="explain_patient",n={libraries:e.libraries,main:e.main,audit_mode:t?"full":"population",patient_ids:t?[e.patient_id]:null,output_columns:e.output_columns??null,parameters:e.parameters??null};v.globals.set("__cleanroom_args",JSON.stringify(n)),v.globals.set("_op_name","translate_cql");const s=v.runPython(`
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
`),r=JSON.parse(s);if(!r.ok)return{id:e.id,type:e.type,ok:!0,envelope:s};const o=e.dataset;o&&((d=o.resources)!=null&&d.length||(c=o.valueset_resources)!=null&&c.length)&&await de(o);const i={capability:e.type,library:e.main.name,sql:r.sql,column_types:r.column_types,tests:e.type==="run_tests"?e.tests:null,patient_id:e.type==="explain_patient"?e.patient_id:null,output_columns:e.output_columns??null,emit_sql:e.type==="evaluate_library"&&e.emit_sql===!0},a=await $e(i);return{id:e.id,type:e.type,ok:!0,envelope:a}}async function de(e){var n;const t=[];for(const s of e.resources??[]){const r=typeof s.resourceType=="string"?s.resourceType:null,o=typeof s.id=="string"?s.id:null;if(o!==null&&!/^[A-Za-z0-9-.]{1,64}$/.test(o)){console.warn("[loadIntoDuckDB] excluded resource with invalid FHIR id:",JSON.stringify(o).slice(0,80),"resourceType:",r);continue}t.push({patient_ref:r==="Patient"?o:Jt(s),resourceType:r??"",id:o,resource:JSON.stringify(s)})}if(await D(),t.length){const s=["DELETE FROM resources",`
      INSERT INTO resources (patient_ref, resourceType, id, resource)
      SELECT patient_ref, resourceType, id, resource FROM (
        SELECT * FROM (VALUES ${t.map(r=>`(${qe(r.patient_ref)}, ${ae(r.resourceType)}, ${qe(r.id)}, ${ae(String(r.resource))})`).join(", ")})
      ) AS t(patient_ref, resourceType, id, resource)
      `];for(const r of s)try{await R(r)}catch(o){throw console.error("[loadIntoDuckDB] statement failed:",String(o),"| sql:",JSON.stringify(r.slice(0,300))),o}}if((n=e.valueset_resources)!=null&&n.length){const{valuesetToRows:s,seedValuesetCache:r}=await import("./valuesetBridge-CCgFbLYo.js"),{rows:o,warnings:i}=s(e.valueset_resources);for(const a of i)console.warn("[valuesetBridge]",a);await r(o,R)}}function Jt(e){const t=e.subject??e.patient;if(!t||typeof t!="object")return null;const n=t.reference;if(typeof n!="string")return null;const s=n.split("/").filter(Boolean);return s.length>=2&&s[s.length-2]==="Patient"?s[s.length-1]:null}function ae(e){return e===null?"NULL":`'${e.replace(/'/g,"''")}'`}function qe(e){return ae(e)}async function R(e){return(await Promise.resolve().then(function(){return st})).runRaw(e)}async function It(e){await pe(),v.globals.set("__vd_json",JSON.stringify(e));const t=v.runPython(`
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
`);return JSON.parse(t)}const Be=(e,t)=>{for(const[n,s]of Object.entries(t))v.globals.set(n,s);return v.runPython(e)},Mt={async exec(e){await R(e)},async probeColumns(e){return(await R(e)).schema.fields.map(n=>n.name)},async query(e){const t=`SELECT * FROM (
${e.trim().replace(/;\s*$/,"")}
) AS _compose_capped LIMIT ${Tt+1}`,n=await R(t),s=n.schema.fields.map(o=>o.name),r=await n.toArray();return{columns:s,rows:r.map(o=>{const i={};for(const a of s)i[a]=o[a]===void 0?null:o[a];return JSON.parse(JSON.stringify(i,Bt))})}}};function le(){return`7f48633ee072‖${ie}`}async function Qt(e,t,n,s,r,o=null){const i=e.nodes[r.index],a=i?i.label:`nodes[${r.index}]`,d=Ge(i??{kind:"view"}),c=(g,L,A,C)=>ce({stop_after:n,wheel:le(),engine_generation:H(),error_type:g,code:L,message:A,reports:C,target:d,target_label:a}),f=ht(e);if(f||!i)return c("ComposeDocumentInvalid","compose_invalid",f??`nodes[${r.index}] does not exist`);const y=rt(t);if(typeof y=="string")return c("ComposeRequestInvalid","compose_request_invalid",y);const w=Ot(e,i);if(!w.ok)return c("ComposeSourceMissing","compose_invalid",w.message);const p=w.tables,h=Ie(i,e),_=w.readsReports,O=Object.values(p).includes(Me);if(_&&!y.provenance)return c("MeasureReportsMissing",Nt,Rt,{missing:!0,stale:!1});await pe();const x=y.provenance,b=x?y.reports:[],N=await et({stop_after:n,composition_id:s,target:d,document_labels:e.nodes.map(g=>g.label),library:vt(i,e),deps:h,tables:p,cache:Lt,wheelTag:le(),engine_generation:H(),planner:$t(Be),engine:Mt,stage:async()=>{if(O&&(await D(),await de(o??{resources:[]})),!_)return;if(await D(),await R(`CREATE OR REPLACE TEMP TABLE ${K} (resource JSON)`),b.length===0){await R(`INSERT INTO ${K} SELECT NULL WHERE false`);return}const g=150;for(let L=0;L<b.length;L+=g){const A=b.slice(L,L+g).map(C=>`('${JSON.stringify(C).replace(/'/g,"''")}')`).join(", ");await R(`INSERT INTO ${K} VALUES ${A}`)}},lintToDiagnostic:g=>({code:"unsupported_feature",severity:"warning",message:`${g.message} (line ${g.line}: ${g.excerpt})`,detail:`lint:${g.code}`,location:{start_line:g.line,start_column:0,end_line:g.line}})});return _&&x&&(N.reports={missing:!1,stale:x.stale,evaluated_at:x.evaluated_at}),N}function Bt(e,t){return typeof t=="bigint"?t.toString():t}async function Vt(e,t){await D();const n=t.map(o=>`('${JSON.stringify(o).replace(/'/g,"''")}')`).join(", "),s=["CREATE OR REPLACE TEMP TABLE __cleanroom_flatten_src (resource JSON)",n?`INSERT INTO __cleanroom_flatten_src VALUES ${n}`:"INSERT INTO __cleanroom_flatten_src SELECT NULL WHERE false"],r={schema:1,ok:!0};try{for(const c of s)await R(c);const o=await R(e),i=o.schema.fields.map(c=>c.name),d=(await o.toArray()).map(c=>{const f={};for(const y of i)f[y]=c[y]===void 0?null:c[y];return f});r.sql=e,r.columns=i,r.rows=JSON.parse(JSON.stringify(d))}catch(o){r.ok=!1,r.diagnostics=[{code:"evaluation_error",severity:"error",message:String(o instanceof Error?o.message:o)}]}finally{try{await R("DROP TABLE IF EXISTS __cleanroom_flatten_src")}catch{}}return JSON.stringify(r)}async function Ft(){if(ue)return{id:0,type:"boot",ok:!0};te=null;const e=Date.now();try{const{loadPyodide:t}=await import(`${ve}pyodide.mjs`);v=await t({indexURL:ve}),await v.loadPackage(["micropip","duckdb","orjson","pyarrow"]);const n=new URL("./fhir4ds_v2-0.0.28-py3-none-any.whl?v=7f48633ee072",import.meta.url).href;v.globals.set("__wheel_url__",n),await v.runPythonAsync(`
import micropip, json

await micropip.install([
    "antlr4-python3-runtime>=4.10",
    "python-dateutil>=2.8",
])
await micropip.install(__wheel_url__, deps=False)
`),v.runPython(`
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
`),ie=v.runPython("__wheel_version__");const s=At(Be);return v.runPython(`
from fhir4ds import operations as _ops
_v = _ops.validate_resource({"resourceType": "Patient", "id": "boot-check"})
assert _v.valid is True, "validate_resource boot smoke failed"
_s = _ops.resource_schema("Patient")
assert _s.ok and any(f["name"] == "gender" for f in _s.fields), \\
    "resource_schema boot smoke failed"
_t = _ops.resource_schema_tree("Observation")
assert _t.ok and any(c["name"] == "valueQuantity" for c in _t.root["children"]), \\
    "resource_schema_tree boot smoke failed"
`),await D(),jt(),{id:0,type:"boot",ok:!0,wheelVersion:ie,bootMs:Date.now()-e,capabilities:{compose:s}}}catch(t){te=t instanceof Error?t.message:String(t);for(const n of V)n();return V.length=0,{id:0,type:"boot",ok:!1,error:te}}}
