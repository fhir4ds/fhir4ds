function U(e){return JSON.stringify(te(e))}function te(e){if(e===null||typeof e!="object")return e;if(Array.isArray(e))return e.map(te);const t=Object.create(null);for(const r of Object.keys(e).sort()){const s=e[r];s!==void 0&&(t[r]=te(s))}return t}function W(e){return typeof e=="object"&&e!==null&&!Array.isArray(e)}function Be(e){return W(e)&&e.resourceType!=="Library"&&"select"in e&&"resource"in e}function Fe(e){return W(e)&&e.resourceType==="Library"}function Se(e,t,r,s,n){if(t===void 0)return{ok:!1,reason:`no dependency supplied for ${String(e.resource)}`};if(Be(t)){const o=s[String(e.resource)];return typeof o!="string"?{ok:!1,reason:`no source table mapped for ${String(e.resource)}`}:{ok:!0,key:U(["vd",e.label,e.resource,o,t])}}if(Fe(t)){if(n.includes(String(e.resource)))return{ok:!1,reason:`dependency walk revisited ${String(e.resource)}`};const o=t.relatedArtifact??[];if(!Array.isArray(o))return{ok:!1,reason:`relatedArtifact of ${String(e.resource)} is not an array`};const i=[];for(const a of o){if(!W(a)||typeof a.label!="string"||typeof a.resource!="string")return{ok:!1,reason:`a relatedArtifact of ${String(e.resource)} has no label/resource`};const p=Se(a,r[a.resource],r,s,[...n,String(e.resource)]);if(!p.ok)return p;i.push(p.key)}return{ok:!0,key:U(["sv",e.label,e.resource,t,i])}}return{ok:!1,reason:`unrecognised dependency shape for ${String(e.resource)}`}}function Ve(e,t,r,s){const n=e.parameter;if(Array.isArray(n)&&n.length>0)return{ok:!1,reason:"the Library declares parameters"};const o=e.relatedArtifact??[];if(!Array.isArray(o))return{ok:!1,reason:"relatedArtifact is not an array"};const i=new Set,a=[];for(const f of o){if(!W(f)||typeof f.label!="string"||typeof f.resource!="string")return{ok:!1,reason:"a relatedArtifact has no label/resource"};if(i.has(f.label))return{ok:!1,reason:`two relatedArtifact entries share the label ${f.label}`};i.add(f.label);const g=Se(f,t[f.resource],t,r,[]);if(!g.ok)return g;a.push(s+U(["block",g.key]))}const{relatedArtifact:p,...l}=e;return{ok:!0,blockKeys:a,queryKey:s+U(["query",l])}}const Ue=64;class Ke{constructor(t=Ue){this.bound=t,this.namespace=null,this.entries=new Map,this.engineMap=new Map}bind(t){this.namespace!==t&&(this.namespace=t,this.entries.clear(),this.engineMap.clear())}currentNamespace(){return this.namespace}get size(){return this.entries.size}getBlock(t){const r=this.touch(t);return r&&"views"in r?r:void 0}putBlock(t,r){this.put(t,{key:t,views:G(r)})}getQuery(t){const r=this.touch(t);return r&&"sql"in r?r:void 0}putQuery(t){this.put(t.key,{key:t.key,sql:t.sql,lint:G(t.lint)})}touch(t){const r=this.entries.get(t);if(r)return this.entries.delete(t),this.entries.set(t,r),G(r)}put(t,r){for(this.entries.delete(t),this.entries.set(t,r);this.entries.size>this.bound;){const s=this.entries.keys().next();if(s.done)return;this.entries.delete(s.value)}}engineGet(t,r){var s;return(s=this.engineMap.get(t))==null?void 0:s.get(me(r))}engineSet(t,r){const s=this.engineMap.get(t)??new Map;for(const[n,o]of s)o.createSql!==r.createSql&&s.delete(n);s.set(me(r.blockKey),{...r}),this.engineMap.set(t,s)}engineDelete(t){this.engineMap.delete(t)}*engineEntries(){for(const[t,r]of this.engineMap)for(const s of r.values())yield[t,s]}}function me(e){return e??"\0uncacheable"}function G(e){return JSON.parse(JSON.stringify(e))}const ke={kind:"sqlquery"};function ze(e,t){const r=i=>`target must be {kind: "sqlquery"} or {kind: "view", index} with index an integer in 0..${t-1} (the document has ${t} view(s)) — ${i}.`,s=JSON.stringify(e)??String(e);if(typeof e!="object"||e===null||Array.isArray(e))return r(`got ${s}`);const{kind:n,index:o}=e;return n==="sqlquery"?{kind:"sqlquery"}:n!=="view"?r(`kind must be "sqlquery" or "view"; got ${JSON.stringify(n)??String(n)}`):typeof o!="number"||!Number.isInteger(o)?r(`index must be an integer; got ${JSON.stringify(o)??String(o)}`):o<0||o>=t?r(`index ${o} is outside 0..${t-1}`):{kind:"view",index:o}}function Ye(e,t){const r=i=>`target must be {kind: "node", index} with index an integer in 0..${t-1} (the document has ${t} node(s)) — ${i}.`,s=JSON.stringify(e)??String(e);if(typeof e!="object"||e===null||Array.isArray(e))return r(`got ${s}`);const{kind:n,index:o}=e;return n!=="node"?r(`kind must be "node"; got ${JSON.stringify(n)??String(n)}`):typeof o!="number"||!Number.isInteger(o)?r(`index must be an integer; got ${JSON.stringify(o)??String(o)}`):o<0||o>=t?r(`index ${o} is outside 0..${t-1}`):{kind:"node",index:o}}function He(e){return e.kind==="view"?{kind:"view",index:0}:{kind:"sqlquery"}}function We(e,t){return e.kind==="sqlquery"?"SQLQuery":t(e.index)}function ye(e,t){return e?{...e}:{code:"evaluation_error",message:t}}function Ze(e,t){return typeof e=="object"&&e!==null&&"diagnostic"in e&&"error_type"in e?e:{error_type:t,diagnostic:{code:"evaluation_error",message:e instanceof Error?e.message:String(e)}}}function J(e){return e instanceof Error?e.message:String(e)}async function Ge(e){var fe,_e;const{stop_after:t,composition_id:r,library:s,deps:n,tables:o,cache:i,planner:a}=e,p=Array.isArray(s.relatedArtifact)?s.relatedArtifact:[],l=ze(e.target??ke,p.length);if(typeof l=="string")return ae({stop_after:t,wheel:e.wheelTag,engine_generation:e.engine_generation,error_type:"ComposeRequestInvalid",code:"compose_request_invalid",message:l});const f=l,g=We(f,u=>{var c;return String((c=p[u])==null?void 0:c.label)}),v=`${e.wheelTag}‖${e.engine_generation}`;i.bind(v);const d={schema:1,ok:!0,stop_after:t,steps:{generate:{status:"not_run",views:[],sql:null,lint:[],reused:[],regenerated:[],query_reused:!1,failed:null},create:{status:"not_run",created:[],reused:[],created_labels:[],dropped:[],create_statements:0,failed:null},execute:{status:"not_run",target:f,target_label:f.kind==="view"?String((fe=p[f.index])==null?void 0:fe.label):"SQLQuery"}},cache:{first_run:!0,mode:"full",planner_calls:0,wheel:e.wheelTag,engine_generation:e.engine_generation},diagnostics:[]},{generate:h,create:y,execute:T}=d.steps,m={library:s,deps:n,tables:o};let _=[],k,O,ue=[];const L=Ve(s,n,o,v),B=p.map(u=>String(u==null?void 0:u.label)),R=f.kind==="view"?f:null;try{if(R){k="",O=[];const u=B[R.index];if(L.ok){const c=L.blockKeys[R.index];let b=i.getBlock(c);if(b)d.cache.mode="all-cached",h.reused=[u];else{const q=await a.parts([R.index],m);d.cache.planner_calls+=1,i.putBlock(c,q.views),b=i.getBlock(c),d.cache.mode="full",h.regenerated=[u]}_=b.views.map(q=>({view:q,blockKey:c})),d.cache.first_run=h.regenerated.length>0}else{d.cache.mode="uncacheable",d.cache.first_run=!0,h.regenerated=[u];const c=await a.parts([R.index],m);d.cache.planner_calls+=1,_=c.views.map(b=>({view:b,blockKey:null}))}if(_.filter(({view:c})=>c.label===u).length!==1)throw new Error(`the planner's block for "${u}" does not hold exactly one view of that label`)}else if(L.ok){const u=L.blockKeys.map(S=>i.getBlock(S)),c=i.getQuery(L.queryKey),b=u.map((S,E)=>S===void 0?E:-1).filter(S=>S>=0);let q=null;if(b.length>0||!c){const S=[...b];c||S.push("query"),q=await a.parts(S,m),d.cache.planner_calls+=1;const E=b.map(A=>({key:L.blockKeys[A],views:[]})),x=new Map(b.map((A,Z)=>[A,E[Z]]));for(const A of q.views)x.get(A.root_index).views.push(A);for(const A of E)i.putBlock(A.key,A.views);!c&&q.sql!==void 0&&i.putQuery({key:L.queryKey,sql:q.sql,lint:q.lint??[]})}_=L.blockKeys.flatMap(S=>{var E;return(((E=i.getBlock(S))==null?void 0:E.views)??[]).map(x=>({view:x,blockKey:S}))});const j=i.getQuery(L.queryKey);k=j.sql,O=j.lint,h.reused=B.filter((S,E)=>u[E]!==void 0),h.regenerated=B.filter((S,E)=>u[E]===void 0),h.query_reused=c!==void 0,d.cache.mode=q===null?"all-cached":h.reused.length===0?"full":"partial",d.cache.first_run=h.reused.length===0&&!h.query_reused}else{d.cache.mode="uncacheable",d.cache.first_run=!0,h.regenerated=B;const u=await a.full(m);d.cache.planner_calls+=1,_=u.views.map(c=>({view:c,blockKey:null})),k=u.sql,O=u.lint}}catch(u){const c=Ze(u,"PlannerFailure");return h.status="failed",h.failed={error_type:c.error_type},d.ok=!1,d.diagnostics.push(ye(c.diagnostic,"the planner failed")),d}h.status="ok",h.views=_.map(({view:u})=>({label:u.label,resource:u.resource,create_sql:u.create_sql}));const pe=R?_.find(({view:u})=>u.label===g).view.sql:k;if(h.sql=R?null:k,h.lint=R?[]:O.map(e.lintToDiagnostic),d.diagnostics.push(...h.lint),ue=_.map(({view:u})=>u.label),d.sql=[..._.map(({view:u})=>u.create_sql),pe].join(`;

`),t==="generate")return d;const C=e.engine;if(!C)throw new Error(`stop_after "${t}" needs an engine`);try{await((_e=e.stage)==null?void 0:_e.call(e))}catch(u){return y.status="failed",y.failed={label:null,resource:null,error_type:"StagingError"},d.ok=!1,d.diagnostics.push({code:"evaluation_error",severity:"error",message:J(u)}),d}if(!R){const u=new Set([...ue,...e.document_labels??[]]),c=new Set;for(const[b,q]of i.engineEntries())if(!(q.compositionId!==r||u.has(b)||c.has(b))){c.add(b);try{await C.exec(q.dropSql),i.engineDelete(b),y.dropped.push(b)}catch(j){d.diagnostics.push({code:"compose_retired_view",severity:"warning",message:`Could not drop the retired view "${b}" (${J(j)}); it will be retried on the next run.`})}}}y.status="ok";const de=u=>[...i.engineEntries()].filter(([c,b])=>c===u&&b.compositionId===r);for(const[u,{view:c,blockKey:b}]of _.entries()){const q=i.engineGet(c.label,b);if(q&&b!==null&&q.createSql===c.create_sql)try{y.created.push({label:c.label,columns:await C.probeColumns(c.columns_sql)}),y.reused.includes(c.label)||y.reused.push(c.label);continue}catch{}try{await C.exec(c.create_sql);const j=await C.probeColumns(c.columns_sql);i.engineSet(c.label,{blockKey:b,compositionId:r,dropSql:c.drop_sql,createSql:c.create_sql}),y.created.push({label:c.label,columns:j}),y.created_labels.push(c.label),y.create_statements+=1}catch(j){const S=new Set([c.label]);for(const x of _.slice(u+1))de(x.view.label).some(([,A])=>A.createSql!==x.view.create_sql)&&S.add(x.view.label);for(const x of S){const A=de(x);if(A.length===0)continue;const Z=c.label===x?c.drop_sql:A[0][1].dropSql;try{await C.exec(Z),i.engineDelete(x),d.diagnostics.push({code:"compose_stale_view_removed",severity:"warning",message:x===c.label?`The view "${x}" could not be re-created; its previous definition was dropped so nothing stale answers under that name.`:`The view "${x}" could not be re-created after "${c.label}" failed; its previous definition was dropped so nothing stale answers under that name.`})}catch(Qe){d.diagnostics.push({code:"compose_stale_view_removed",severity:"warning",message:`The view "${x}" could not be re-created, and its PREVIOUS definition could not be dropped either (${J(Qe)}); it may still answer under that name.`})}}const E=await a.wrapCreateFailure(c.label,c.resource,J(j));return y.status="failed",y.failed={label:c.label,resource:c.resource,error_type:E.error_type},d.ok=!1,d.diagnostics.push(ye(E.diagnostic,"the view could not be created")),d}}if(t==="create")return d;try{const u=await C.query(pe);T.status="ok",T.target=f,T.target_label=g,T.columns=u.columns,T.row_count=u.rows.length,d.columns=u.columns,d.rows=u.rows}catch(u){T.status="failed",d.ok=!1,d.diagnostics.push({code:"evaluation_error",severity:"error",message:J(u)})}return d}function ae(e){const t=e.target??ke;return{schema:1,ok:!1,stop_after:e.stop_after,steps:{generate:{status:"failed",views:[],sql:null,lint:[],reused:[],regenerated:[],query_reused:!1,failed:{error_type:e.error_type}},create:{status:"not_run",created:[],reused:[],created_labels:[],dropped:[],create_statements:0,failed:null},execute:{status:"not_run",target:t,target_label:e.target_label??"SQLQuery"}},cache:{first_run:!0,mode:"uncacheable",planner_calls:0,wheel:e.wheel,engine_generation:e.engine_generation},...e.reports?{reports:e.reports}:{},diagnostics:[{code:e.code,severity:"error",message:e.message}]}}function Xe(e){const t=o=>`measure_reports must be { reports, provenance }: the session's MeasureReports (reports, an array) with where they came from (provenance { evaluated_at, stale }), or both null when the measure was never evaluated — ${o}.`,r=JSON.stringify(e)??String(e);if(typeof e!="object"||e===null||Array.isArray(e))return t(`got ${r}`);const{reports:s,provenance:n}=e;return n===null?s!==null?t("provenance is null but reports is not (reports without an evaluation are not the session's)"):{reports:null,provenance:null}:typeof n!="object"||Array.isArray(n)||typeof n.evaluated_at!="string"||typeof n.stale!="boolean"?t(`provenance must be { evaluated_at, stale } or null; got ${JSON.stringify(n)??String(n)}`):Array.isArray(s)?{reports:s,provenance:n}:t("provenance is present but reports is not an array (the evaluation's reports are missing)")}let K=null,F=null,xe=0;function z(){return xe}async function D(){K||(F||(F=(async()=>{const{createDuckDBConnection:e}=await import("./duckdb-wasm-pbYOKADz.js"),{conn:t}=await e();await t.query(`
        CREATE TABLE IF NOT EXISTS resources (
          patient_ref VARCHAR,
          resourceType VARCHAR,
          id VARCHAR,
          resource JSON
        )
      `),K={conn:t},xe+=1})().catch(e=>{throw F=null,e})),await F)}async function et(e){return await D(),K.conn.query(e)}function I(e,t){if(e==null)return null;const r=typeof e;if(r==="bigint")return t!==void 0&&t>0?Number(e)/Math.pow(10,t):Number(e);if(r==="number"||r==="boolean"||r==="string")return e;if(Array.isArray(e))return e.map(s=>I(s));if(r==="object"){if(typeof e.toArray=="function")return I(e.toArray());const s=String(e);if(/^-?\d+(?:\.\d+)?$/.test(s)){const o=Number(s);return t!==void 0&&t>0?o/Math.pow(10,t):o}const n={};for(const[o,i]of Object.entries(e))typeof i!="function"&&(n[o]=I(i));return n}return String(e)}function tt(e){var n;const t=e.schema.fields.map(o=>o.name),r={};for(const o of e.schema.fields)r[o.name]=o.type.typeId===7?o.scale??((n=o.type)==null?void 0:n.scale)??0:void 0;const s=[];if(typeof e.toArray=="function"){for(const o of e.toArray()){const i={};for(const a of t)i[a]=I(o[a],r[a]);s.push(i)}return{columns:t,rows:s}}throw new Error("duckdb-wasm result exposes neither toArray nor columns")}async function Ee(e){await D();const t=Date.now();let r;try{r=await K.conn.query(e.sql)}catch(i){const a=i instanceof Error?i.message:String(i);return console.error("[executor] SQL failed:",a,"| sql length:",e.sql.length,"| head:",JSON.stringify(e.sql.slice(0,200)),"| tail:",JSON.stringify(e.sql.slice(-120))),JSON.stringify({schema:1,ok:!1,diagnostics:[{code:"evaluation_error",severity:"error",message:a,detail:"duckdb-wasm execution"}]})}const s={evaluate:Date.now()-t},{columns:n,rows:o}=tt(r);if(e.capability==="evaluate_library"){const i={schema:1,ok:!0,patient_count:o.length,columns:n,rows:o,column_types:Ae(e.column_types,n,e.output_columns??null),timing_ms:{evaluate:s.evaluate}};return e.emit_sql&&(i.sql=e.sql),JSON.stringify(i)}if(e.capability==="run_tests")return JSON.stringify(Te(o,n,e));if(e.capability==="explain_patient")return JSON.stringify(Oe(o,n,e));throw new Error(`unknown execution capability: ${e.capability}`)}function Ae(e,t,r){const s={};for(const n of t){if(n==="patient_id")continue;const o=(r==null?void 0:r[n])??n;s[n]=e[o]??"Any"}return s}function $e(e,t,r){const s=t.population??t.define??"";if(s in e)return e[s];for(const[n,o]of Object.entries(r??{}))if(o===s)return e[n];return null}function Te(e,t,r){var p;const s=new Map;for(const l of e){const f=String(l.patient_id??"");s.set(f,l)}const n=[];let o=0;const i=((p=r.tests)==null?void 0:p.cases)??[];for(const l of i){const f=s.get(l.patient);if(!f){n.push({patient:l.patient,target:l.population??l.define??"",expected:l.expect,actual:null,reason:"unknown patient: not present in evaluation results"});continue}const g=$e(f,l,r.output_columns??null);if(g==null){n.push({patient:l.patient,target:l.population??l.define??"",expected:l.expect,actual:null,reason:`unknown population/define column: '${l.population??l.define}'`});continue}const v=!!g;v!==l.expect?n.push({patient:l.patient,target:l.population??l.define??"",expected:l.expect,actual:v,reason:null}):o+=1}const a={};for(const l of t)l!=="patient_id"&&(a[l]=e.filter(f=>f[l]===!0).length);return{schema:1,ok:!0,passed:n.length===0,library:r.library??"",patients_evaluated:e.length,summary:a,tests:{total:i.length,passed:o,failed:n.length,failures:n},timing_ms:{}}}function re(e){if(!Array.isArray(e))return e;const[t,r,s,n,o,i]=e;return{target:t,attribute:r,value:s,operator:n,threshold:o,trace:Array.isArray(i)?i:[]}}function Oe(e,t,r){if(!e.length)return{schema:1,ok:!1,diagnostics:[{code:"not_found",severity:"error",message:`patient '${r.patient_id}' not present in evaluation results`}],patient_id:r.patient_id??"",populations:{},definitions:[]};const s=e[0],n={},o={};for(const i of t){if(i==="patient_id")continue;const a=s[i];if(typeof a=="boolean")n[i]=a;else if(a&&typeof a=="object"&&"result"in a){const p=a;n[i]=!!p.result,o[i]=Array.isArray(p.evidence)?p.evidence.map(re):[]}else if(Array.isArray(a)&&a.length===2){n[i]=!!a[0];const p=a[1];o[i]=Array.isArray(p)?p.map(re):[]}}return{schema:1,ok:!0,patient_id:r.patient_id??"",populations:n,definitions:Object.entries(o).map(([i,a])=>({column:i,result:n[i]??null,evidence:a}))}}var rt=Object.freeze({__proto__:null,buildEvidenceEnvelope:Oe,buildVerifyEnvelope:Te,caseValue:$e,engineGeneration:z,initDuckDB:D,jsonSafe:I,mapColumnTypes:Ae,namedEvidence:re,runRaw:et,runSqlOnDuckDB:Ee});const Ne="http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery",nt="http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLView",Le="sql-query",ot="sql-view",st="http://hl7.org/fhir/uv/sql-on-fhir/CodeSystem/LibraryTypesCodes",it="application/sql;dialect=duckdb",at={library:"https://example.org/SQL/"},lt=/^[A-Za-z][A-Za-z0-9_]*$/;function Y(e){return e.kind==="query"}function M(e){return e.kind==="view"}function he(e){return typeof e=="object"&&e!==null&&!Array.isArray(e)}function ct(e){return typeof e!="string"||e===""?"A label is required — it is the table name the SQL references.":lt.test(e)?null:"A label starts with a letter and continues with letters, digits or underscores (it is a table name in SQL)."}function X(e,t){return`nodes[${e}] ("${String((t==null?void 0:t.label)??"")}")`}function ut(e){const t=new Map,r=new Map;for(const[s,n]of e.nodes.entries()){if(!he(n))return`nodes[${s}] must be an object.`;const o=X(s,n),i=ct(n.label);if(i)return`${o}.label: ${i}`;if(typeof n.resource!="string"||n.resource.trim()==="")return`${o}.resource must be a non-empty canonical URL identifying the node.`;const a=t.get(n.label);if(a!==void 0)return`${X(a,e.nodes[a])} and ${o} share the label "${n.label}"; each node needs its own (it is a table name, and two editors would write one table).`;t.set(n.label,s);const p=r.get(n.resource);if(p!==void 0)return`${X(p,e.nodes[p])} and ${o} share the canonical ${JSON.stringify(n.resource)}; each node needs its own (it is what the Library depends on and what the dependency map is keyed by).`;if(r.set(n.resource,s),n.kind==="query"){if(typeof n.sql!="string"||n.sql.trim()==="")return`${o}.sql must be a non-empty SQL body.`;if(!Array.isArray(n.dependsOn)||!n.dependsOn.every(l=>typeof l=="string"&&l!==""))return`${o}.dependsOn must be an array of labels of other nodes in this composition.`}else if(n.kind==="view"){if(!he(n.viewDefinition))return`${o}.viewDefinition must be a ViewDefinition object.`}else return`${o}.kind must be "view" or "query" (got ${JSON.stringify(n.kind)}).`;if(n.source!==void 0&&n.source!=="dataset"&&n.source!=="measureReports")return`${o}.source must be "dataset" or "measureReports" (got ${JSON.stringify(n.source)}).`}return null}function H(e,t){return e.split(/[^A-Za-z0-9]+/).filter(Boolean).map((n,o)=>o===0?n.charAt(0).toLowerCase()+n.slice(1):n.charAt(0).toUpperCase()+n.slice(1)).join("").slice(0,60)||t}function ne(e){return e.name.trim().toLowerCase().replace(/[^a-z0-9]+/g,"-").replace(/^-+|-+$/g,"").slice(0,60)||"sqlquery-composition"}function Re(e){return H(e.name.trim(),"SqlqueryComposition")}function P(e){return e.replace(/[^A-Za-z0-9]+/g,"-").replace(/^-+|-+$/g,"").toLowerCase()}function pt(e){const t=new TextEncoder().encode(e);let r="";for(const s of t)r+=String.fromCharCode(s);return btoa(r)}function je(e){const t={resourceType:"Library",id:e.id,url:e.url,name:e.name,status:"active",type:{coding:[{system:st,code:e.typeCode}]},meta:{profile:[e.profile]},content:[{contentType:it,data:pt(e.sql)}]};return e.title!==void 0&&(t.title=e.title),e.description!==void 0&&(t.description=e.description),t}function Ce(e,t){var r;return{type:"depends-on",label:e,resource:((r=De(t,e))==null?void 0:r.resource)??e}}function Pe(e,t,r){const s=r==="entry";return{...je({id:(s?`${P(ne(t))}-${P(e.label)}`:P(e.label)||"sqlview").slice(0,64),url:e.resource,name:s?H(`${Re(t)} ${e.label}`,"SqlqueryComposition"):H(e.label,"SqlView"),...s?{title:`${t.name} · ${e.label}`}:{},...s&&t.description?{description:t.description}:{},profile:s?Ne:nt,typeCode:s?Le:ot,sql:e.sql}),relatedArtifact:e.dependsOn.map(n=>Ce(n,t))}}const dt="https://sql-on-fhir.org/ig/StructureDefinition/ViewDefinition";function be(e){return{...e.viewDefinition,url:e.resource,resourceType:dt}}function De(e,t){return e.nodes.find(r=>r.label===t)}function ft(e,t){const r=[],s=new Set([e.label]),n=o=>{if(Y(o))for(const i of o.dependsOn){if(s.has(i))continue;const a=De(t,i);a&&(s.add(i),n(a),r.push(a))}};return n(e),{dependencies:r,queries:r.filter(Y),views:r.filter(M)}}function _t(e,t){return Y(e)?Pe(e,t,"entry"):{...je({id:`${P(ne(t))}-${P(e.label)}`.slice(0,64),url:`${at.library}${P(ne(t))}-${P(e.label)}`.slice(0,64),name:H(`${Re(t)} ${e.label}`,"SqlqueryComposition"),profile:Ne,typeCode:Le,sql:`SELECT * FROM "${e.label}"`}),relatedArtifact:[Ce(e.label,t)]}}function mt(e,t){const r={};if(M(e))return r[e.resource]=be(e),r;for(const s of ft(e,t).dependencies)r[s.resource]=Y(s)?Pe(s,t,"dependency"):be(s);return r}function yt(){let e=Promise.resolve(),t=0;return Object.defineProperty(s=>{t+=1;const n=e.then(()=>s()),o=()=>{t-=1};return e=n.then(o,o),n},"pending",{get:()=>t})}const ht=`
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
`,bt=`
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
`,gt=`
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
`,wt=`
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
`;function ge(e){return{__lib_json:JSON.stringify(e.library),__deps_json:JSON.stringify(e.deps),__tables_json:JSON.stringify(e.tables)}}function vt(e){const t=(r,s)=>{let n;try{n=JSON.parse(e(r,s))}catch(i){return Promise.reject({error_type:"PlannerUnavailable",diagnostic:{code:"evaluation_error",message:String(i instanceof Error?i.message:i)}})}const o=n;return o.ok?Promise.resolve(o.plan):Promise.reject({error_type:String(o.error_type),diagnostic:o.diagnostic})};return{parts:(r,s)=>t(ht,{...ge(s),__parts_json:JSON.stringify(r)}),full:r=>t(bt,ge(r)),wrapCreateFailure:async(r,s,n)=>JSON.parse(e(gt,{__label:r,__resource:s,__message:n}))}}function qt(e){try{return JSON.parse(e(wt,{}))}catch(t){return{ok:!1,reason:String(t instanceof Error?t.message:t),version:null}}}const we="https://cdn.jsdelivr.net/pyodide/v0.27.7/full/";let w=null,le=!1,oe="";const St=new Ke;let ee=null;const Q=[];function kt(){le=!0;for(const e of Q)e();Q.length=0}async function ce(){le||await new Promise(e=>Q.push(e))}const xt=yt(),ve=async e=>{try{const t=await Et(e);self.postMessage(t)}catch(t){self.postMessage({id:e.id,type:e.type,ok:!1,error:t instanceof Error?t.message:String(t)})}};self.onmessage=e=>{const t=e.data;if(t.type==="compose_sqlquery"){xt(()=>ve(t));return}ve(t)};async function Et(e){var t;switch(e.type){case"boot":return Ct();default:await ce()}switch(e.type){case"parse_cql":return $(e,"parse_cql",{text:e.text,include_ast:e.include_ast===!0});case"compare_evidence":return $(e,"compare_evidence",{baseline:e.baseline,current:e.current,output_columns:e.output_columns??null});case"translate_cql":return $(e,"translate_cql",{libraries:e.libraries,main:e.main,audit_mode:e.audit_mode??"none",patient_ids:e.patient_ids??null});case"fhirpath_eval":return $(e,"fhirpath_eval",{path:e.path,resource:e.resource});case"validate_resource":return $(e,"validate_resource",{resource:e.resource});case"resource_schema":return $(e,"resource_schema",{resource_type:e.resource_type});case"resource_schema_tree":return $(e,"resource_schema_tree",{resource_type:e.resource_type,depth:e.depth??null});case"load_dataset":return $(e,"load_dataset",{dataset:e.dataset});case"measure_from_definitions":return $(e,"measure_from_definitions",{libraries:e.libraries,main:e.main,mapping:e.mapping??null,library_urls:e.library_urls??null});case"dependency_closure":return $(e,"dependency_closure",{libraries:e.libraries,main:e.main});case"measure_population_map":return $(e,"measure_population_map",{measure:e.measure});case"measure_report_from_rows":return $(e,"measure_report_from_rows",{measure:e.measure,rows:e.rows,columns:e.columns,period_start:e.period_start??null,period_end:e.period_end??null});case"rows_from_measure_reports":return $(e,"rows_from_measure_reports",{reports:e.reports,population_codes:e.population_codes??null});case"flatten_view":{const r=await Tt(e.view_definition);if(!r.ok)return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify({schema:1,ok:!1,diagnostics:r.diagnostics})};const s=await jt(r.sql,e.resources);return{id:e.id,type:e.type,ok:!0,envelope:s}}case"compose_sqlquery":{const r=Ye(e.target,e.compose.nodes.length);if(typeof r=="string")return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify(ae({stop_after:e.stop_after,wheel:ie(),engine_generation:z(),error_type:"ComposeRequestInvalid",code:"compose_request_invalid",message:r,target:{kind:"view",index:0},target_label:((t=e.compose.nodes[e.compose.nodes.length-1])==null?void 0:t.label)??""}))};const s=await Lt(e.compose,e.measure_reports,e.stop_after,e.composition_id,r);return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify(s)}}case"evaluate_snippet":return await At(e);case"evaluate_library":case"run_tests":case"explain_patient":return await Je(e)}}async function At(e){var g;const t=e.snippet.trim();if(!t)return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify({schema:1,ok:!1,diagnostics:[{code:"input_error",message:"snippet must be a non-empty string"}]})};const r=(((g=t.match(/^[A-Za-z]+/))==null?void 0:g[0])??"").toLowerCase(),s=new Set(["define","valueset","codesystem","code","parameter","context","using","include"]),n=r==="library",o=s.has(r);let i,a,p=0;if(n)i=t,a=void 0;else if(o){const v=/^\s*define\b/m.exec(e.main.text),y=(v?e.main.text.slice(0,v.index):e.main.text).split(`
`).filter(T=>{var O;const m=(((O=T.match(/^\s*([A-Za-z]+)/))==null?void 0:O[1])??"").toLowerCase();if(!s.has(m))return!0;if(m==="using")return!/^\s*using\b/m.test(t);const _=T.match(/"([^"]+)"|^\s*[A-Za-z]+\s+([A-Za-z][\w-]*)/),k=(_==null?void 0:_[1])??(_==null?void 0:_[2]);return k?!new RegExp(`\\b${m}\\s+"${k}"|\\b${m}\\s+${k}\\b`).test(t):!0}).join(`
`);p=(y.match(/\n/g)??[]).length,i=`${y}${t}
`,a=void 0}else p=(e.main.text.match(/\n/g)??[]).length+(e.main.text.endsWith(`
`)?1:2),i=`${e.main.text}
define "__snippet__":
  (${t})
`,a={snippet:"__snippet__"};const l={...e.main,text:i},f=await Je({...e,type:"evaluate_library",main:l,output_columns:a,emit_sql:!0});try{const v=JSON.parse(f.envelope);if(v.cql=i,p>0){const d=t.split(`
`).length;for(const h of v.diagnostics??[]){const y=h.location;y&&(y.start_line!=null&&y.start_line>=p&&(y.start_line=Math.min(y.start_line-p,d)),y.end_line!=null&&y.end_line>=p&&(y.end_line=Math.min(y.end_line-p,d)))}}return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify(v)}}catch{return{id:e.id,type:e.type,ok:!0,envelope:f.envelope}}}async function $(e,t,r){var n;if(t==="load_dataset"){const o=r.dataset;await Ie(o);const i=((n=o.resources)==null?void 0:n.length)??0,a={};for(const l of o.resources??[]){const f=l.resourceType??"Unknown";a[f]=(a[f]??0)+1}const p=JSON.stringify({schema:1,ok:!0,resource_counts:a,total:i});return{id:e.id,type:t,ok:!0,envelope:p}}w.globals.set("_op_name",t),w.globals.set("__cleanroom_args",JSON.stringify(r));const s=w.runPython(`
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
`);return{id:e.id,type:t,ok:!0,envelope:s}}async function Je(e){var p,l;const t=e.type==="explain_patient",r={libraries:e.libraries,main:e.main,audit_mode:t?"full":"population",patient_ids:t?[e.patient_id]:null,output_columns:e.output_columns??null,parameters:e.parameters??null};w.globals.set("__cleanroom_args",JSON.stringify(r)),w.globals.set("_op_name","translate_cql");const s=w.runPython(`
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
`),n=JSON.parse(s);if(!n.ok)return{id:e.id,type:e.type,ok:!0,envelope:s};const o=e.dataset;o&&((p=o.resources)!=null&&p.length||(l=o.valueset_resources)!=null&&l.length)&&await Ie(o);const i={capability:e.type,library:e.main.name,sql:n.sql,column_types:n.column_types,tests:e.type==="run_tests"?e.tests:null,patient_id:e.type==="explain_patient"?e.patient_id:null,output_columns:e.output_columns??null,emit_sql:e.type==="evaluate_library"&&e.emit_sql===!0},a=await Ee(i);return{id:e.id,type:e.type,ok:!0,envelope:a}}async function Ie(e){var r;const t=[];for(const s of e.resources??[]){const n=typeof s.resourceType=="string"?s.resourceType:null,o=typeof s.id=="string"?s.id:null;if(o!==null&&!/^[A-Za-z0-9-.]{1,64}$/.test(o)){console.warn("[loadIntoDuckDB] excluded resource with invalid FHIR id:",JSON.stringify(o).slice(0,80),"resourceType:",n);continue}t.push({patient_ref:n==="Patient"?o:$t(s),resourceType:n??"",id:o,resource:JSON.stringify(s)})}if(await D(),t.length){const s=["DELETE FROM resources",`
      INSERT INTO resources (patient_ref, resourceType, id, resource)
      SELECT patient_ref, resourceType, id, resource FROM (
        SELECT * FROM (VALUES ${t.map(n=>`(${qe(n.patient_ref)}, ${se(n.resourceType)}, ${qe(n.id)}, ${se(String(n.resource))})`).join(", ")})
      ) AS t(patient_ref, resourceType, id, resource)
      `];for(const n of s)try{await N(n)}catch(o){throw console.error("[loadIntoDuckDB] statement failed:",String(o),"| sql:",JSON.stringify(n.slice(0,300))),o}}if((r=e.valueset_resources)!=null&&r.length){const{valuesetToRows:s,seedValuesetCache:n}=await import("./valuesetBridge-CCgFbLYo.js"),{rows:o,warnings:i}=s(e.valueset_resources);for(const a of i)console.warn("[valuesetBridge]",a);await n(o,N)}}function $t(e){const t=e.subject??e.patient;if(!t||typeof t!="object")return null;const r=t.reference;if(typeof r!="string")return null;const s=r.split("/").filter(Boolean);return s.length>=2&&s[s.length-2]==="Patient"?s[s.length-1]:null}function se(e){return e===null?"NULL":`'${e.replace(/'/g,"''")}'`}function qe(e){return se(e)}async function N(e){return(await Promise.resolve().then(function(){return rt})).runRaw(e)}async function Tt(e){await ce(),w.globals.set("__vd_json",JSON.stringify(e));const t=w.runPython(`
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
`);return JSON.parse(t)}const V="__cleanroom_compose_reports",Ot="resources",Me=(e,t)=>{for(const[r,s]of Object.entries(t))w.globals.set(r,s);return w.runPython(e)},Nt={async exec(e){await N(e)},async probeColumns(e){return(await N(e)).schema.fields.map(r=>r.name)},async query(e){const t=await N(e),r=t.schema.fields.map(n=>n.name),s=await t.toArray();return{columns:r,rows:s.map(n=>{const o={};for(const i of r)o[i]=n[i]===void 0?null:n[i];return JSON.parse(JSON.stringify(o,Rt))})}}};function ie(){return`7f48633ee072‖${oe}`}async function Lt(e,t,r,s,n){const o=e.nodes[n.index],i=o?o.label:`nodes[${n.index}]`,a=He(o??{kind:"view"}),p=(m,_,k,O)=>ae({stop_after:r,wheel:ie(),engine_generation:z(),error_type:m,code:_,message:k,reports:O,target:a,target_label:i}),l=ut(e);if(l||!o)return p("ComposeDocumentInvalid","compose_invalid",l??`nodes[${n.index}] does not exist`);const f=Xe(t);if(typeof f=="string")return p("ComposeRequestInvalid","compose_request_invalid",f);const g={};for(const[m,_]of e.nodes.entries())if(M(_)&&_.source===void 0)return p("ComposeSourceMissing","compose_invalid",`nodes[${m}] ("${_.label}") must say which table it reads: source "dataset" (the loaded resources) or "measureReports" (the CQL output).`);const v=mt(o,e);for(const m of Object.keys(v)){const _=e.nodes.find(k=>k.resource===m);_&&M(_)&&(g[m]=_.source==="measureReports"?V:Ot)}const d=e.nodes.some(m=>M(m)&&m.source==="measureReports");if(d&&!f.provenance)return p("MeasureReportsMissing","measure_reports_missing","No MeasureReports in this session — evaluate the measure first. (A view of this composition reads them; an empty table is never staged in their place.)",{missing:!0,stale:!1});await ce();const h=f.provenance,y=h?f.reports:[],T=await Ge({stop_after:r,composition_id:s,target:a,document_labels:e.nodes.map(m=>m.label),library:_t(o,e),deps:v,tables:g,cache:St,wheelTag:ie(),engine_generation:z(),planner:vt(Me),engine:Nt,stage:async()=>{if(!d)return;if(await D(),await N(`CREATE OR REPLACE TEMP TABLE ${V} (resource JSON)`),y.length===0){await N(`INSERT INTO ${V} SELECT NULL WHERE false`);return}const m=150;for(let _=0;_<y.length;_+=m){const k=y.slice(_,_+m).map(O=>`('${JSON.stringify(O).replace(/'/g,"''")}')`).join(", ");await N(`INSERT INTO ${V} VALUES ${k}`)}},lintToDiagnostic:m=>({code:"unsupported_feature",severity:"warning",message:`${m.message} (line ${m.line}: ${m.excerpt})`,detail:`lint:${m.code}`,location:{start_line:m.line,start_column:0,end_line:m.line}})});return d&&h&&(T.reports={missing:!1,stale:h.stale,evaluated_at:h.evaluated_at}),T}function Rt(e,t){return typeof t=="bigint"?t.toString():t}async function jt(e,t){await D();const r=t.map(o=>`('${JSON.stringify(o).replace(/'/g,"''")}')`).join(", "),s=["CREATE OR REPLACE TEMP TABLE __cleanroom_flatten_src (resource JSON)",r?`INSERT INTO __cleanroom_flatten_src VALUES ${r}`:"INSERT INTO __cleanroom_flatten_src SELECT NULL WHERE false"],n={schema:1,ok:!0};try{for(const l of s)await N(l);const o=await N(e),i=o.schema.fields.map(l=>l.name),p=(await o.toArray()).map(l=>{const f={};for(const g of i)f[g]=l[g]===void 0?null:l[g];return f});n.sql=e,n.columns=i,n.rows=JSON.parse(JSON.stringify(p))}catch(o){n.ok=!1,n.diagnostics=[{code:"evaluation_error",severity:"error",message:String(o instanceof Error?o.message:o)}]}finally{try{await N("DROP TABLE IF EXISTS __cleanroom_flatten_src")}catch{}}return JSON.stringify(n)}async function Ct(){if(le)return{id:0,type:"boot",ok:!0};ee=null;const e=Date.now();try{const{loadPyodide:t}=await import(`${we}pyodide.mjs`);w=await t({indexURL:we}),await w.loadPackage(["micropip","duckdb","orjson","pyarrow"]);const r=new URL("./fhir4ds_v2-0.0.28-py3-none-any.whl?v=7f48633ee072",import.meta.url).href;w.globals.set("__wheel_url__",r),await w.runPythonAsync(`
import micropip, json

await micropip.install([
    "antlr4-python3-runtime>=4.10",
    "python-dateutil>=2.8",
])
await micropip.install(__wheel_url__, deps=False)
`),w.runPython(`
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
`),oe=w.runPython("__wheel_version__");const s=qt(Me);return w.runPython(`
from fhir4ds import operations as _ops
_v = _ops.validate_resource({"resourceType": "Patient", "id": "boot-check"})
assert _v.valid is True, "validate_resource boot smoke failed"
_s = _ops.resource_schema("Patient")
assert _s.ok and any(f["name"] == "gender" for f in _s.fields), \\
    "resource_schema boot smoke failed"
_t = _ops.resource_schema_tree("Observation")
assert _t.ok and any(c["name"] == "valueQuantity" for c in _t.root["children"]), \\
    "resource_schema_tree boot smoke failed"
`),await D(),kt(),{id:0,type:"boot",ok:!0,wheelVersion:oe,bootMs:Date.now()-e,capabilities:{compose:s}}}catch(t){ee=t instanceof Error?t.message:String(t);for(const r of Q)r();return Q.length=0,{id:0,type:"boot",ok:!1,error:ee}}}
