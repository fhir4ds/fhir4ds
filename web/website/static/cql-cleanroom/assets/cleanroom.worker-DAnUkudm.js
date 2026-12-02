function ve(e){const t=s=>`measure_reports must be { reports, provenance }: the session's MeasureReports (reports, an array) with where they came from (provenance { evaluated_at, stale }), or both null when the measure was never evaluated — ${s}.`,n=JSON.stringify(e)??String(e);if(typeof e!="object"||e===null||Array.isArray(e))return t(`got ${n}`);const{reports:r,provenance:o}=e;return o===null?r!==null?t("provenance is null but reports is not (reports without an evaluation are not the session's)"):{reports:null,provenance:null}:typeof o!="object"||Array.isArray(o)||typeof o.evaluated_at!="string"||typeof o.stale!="boolean"?t(`provenance must be { evaluated_at, stale } or null; got ${JSON.stringify(o)??String(o)}`):Array.isArray(r)?{reports:r,provenance:o}:t("provenance is present but reports is not an array (the evaluation's reports are missing)")}let M=null,D=null,ie=0;function U(){return ie}async function T(){M||(D||(D=(async()=>{const{createDuckDBConnection:e}=await import("./duckdb-wasm-pbYOKADz.js"),{conn:t}=await e();await t.query(`
        CREATE TABLE IF NOT EXISTS resources (
          patient_ref VARCHAR,
          resourceType VARCHAR,
          id VARCHAR,
          resource JSON
        )
      `),M={conn:t},ie+=1})().catch(e=>{throw D=null,e})),await D)}async function qe(e){return await T(),M.conn.query(e)}function R(e,t){if(e==null)return null;const n=typeof e;if(n==="bigint")return t!==void 0&&t>0?Number(e)/Math.pow(10,t):Number(e);if(n==="number"||n==="boolean"||n==="string")return e;if(Array.isArray(e))return e.map(r=>R(r));if(n==="object"){if(typeof e.toArray=="function")return R(e.toArray());const r=String(e);if(/^-?\d+(?:\.\d+)?$/.test(r)){const s=Number(r);return t!==void 0&&t>0?s/Math.pow(10,t):s}const o={};for(const[s,i]of Object.entries(e))typeof i!="function"&&(o[s]=R(i));return o}return String(e)}function Se(e){var o;const t=e.schema.fields.map(s=>s.name),n={};for(const s of e.schema.fields)n[s.name]=s.type.typeId===7?s.scale??((o=s.type)==null?void 0:o.scale)??0:void 0;const r=[];if(typeof e.toArray=="function"){for(const s of e.toArray()){const i={};for(const c of t)i[c]=R(s[c],n[c]);r.push(i)}return{columns:t,rows:r}}throw new Error("duckdb-wasm result exposes neither toArray nor columns")}async function ae(e){await T();const t=Date.now();let n;try{n=await M.conn.query(e.sql)}catch(i){const c=i instanceof Error?i.message:String(i);return console.error("[executor] SQL failed:",c,"| sql length:",e.sql.length,"| head:",JSON.stringify(e.sql.slice(0,200)),"| tail:",JSON.stringify(e.sql.slice(-120))),JSON.stringify({schema:1,ok:!1,diagnostics:[{code:"evaluation_error",severity:"error",message:c,detail:"duckdb-wasm execution"}]})}const r={evaluate:Date.now()-t},{columns:o,rows:s}=Se(n);if(e.capability==="evaluate_library"){const i={schema:1,ok:!0,patient_count:s.length,columns:o,rows:s,column_types:le(e.column_types,o,e.output_columns??null),timing_ms:{evaluate:r.evaluate}};return e.emit_sql&&(i.sql=e.sql),JSON.stringify(i)}if(e.capability==="run_tests")return JSON.stringify(ue(s,o,e));if(e.capability==="explain_patient")return JSON.stringify(pe(s,o,e));throw new Error(`unknown execution capability: ${e.capability}`)}function le(e,t,n){const r={};for(const o of t){if(o==="patient_id")continue;const s=(n==null?void 0:n[o])??o;r[o]=e[s]??"Any"}return r}function ce(e,t,n){const r=t.population??t.define??"";if(r in e)return e[r];for(const[o,s]of Object.entries(n??{}))if(s===r)return e[o];return null}function ue(e,t,n){var p;const r=new Map;for(const a of e){const u=String(a.patient_id??"");r.set(u,a)}const o=[];let s=0;const i=((p=n.tests)==null?void 0:p.cases)??[];for(const a of i){const u=r.get(a.patient);if(!u){o.push({patient:a.patient,target:a.population??a.define??"",expected:a.expect,actual:null,reason:"unknown patient: not present in evaluation results"});continue}const _=ce(u,a,n.output_columns??null);if(_==null){o.push({patient:a.patient,target:a.population??a.define??"",expected:a.expect,actual:null,reason:`unknown population/define column: '${a.population??a.define}'`});continue}const f=!!_;f!==a.expect?o.push({patient:a.patient,target:a.population??a.define??"",expected:a.expect,actual:f,reason:null}):s+=1}const c={};for(const a of t)a!=="patient_id"&&(c[a]=e.filter(u=>u[a]===!0).length);return{schema:1,ok:!0,passed:o.length===0,library:n.library??"",patients_evaluated:e.length,summary:c,tests:{total:i.length,passed:s,failed:o.length,failures:o},timing_ms:{}}}function K(e){if(!Array.isArray(e))return e;const[t,n,r,o,s,i]=e;return{target:t,attribute:n,value:r,operator:o,threshold:s,trace:Array.isArray(i)?i:[]}}function pe(e,t,n){if(!e.length)return{schema:1,ok:!1,diagnostics:[{code:"not_found",severity:"error",message:`patient '${n.patient_id}' not present in evaluation results`}],patient_id:n.patient_id??"",populations:{},definitions:[]};const r=e[0],o={},s={};for(const i of t){if(i==="patient_id")continue;const c=r[i];if(typeof c=="boolean")o[i]=c;else if(c&&typeof c=="object"&&"result"in c){const p=c;o[i]=!!p.result,s[i]=Array.isArray(p.evidence)?p.evidence.map(K):[]}else if(Array.isArray(c)&&c.length===2){o[i]=!!c[0];const p=c[1];s[i]=Array.isArray(p)?p.map(K):[]}}return{schema:1,ok:!0,patient_id:n.patient_id??"",populations:o,definitions:Object.entries(s).map(([i,c])=>({column:i,result:o[i]??null,evidence:c}))}}var ke=Object.freeze({__proto__:null,buildEvidenceEnvelope:pe,buildVerifyEnvelope:ue,caseValue:ce,engineGeneration:U,initDuckDB:T,jsonSafe:R,mapColumnTypes:le,namedEvidence:K,runRaw:qe,runSqlOnDuckDB:ae});const xe="http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery",Ee="http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLView",Ae="sql-query",Te="sql-view",Oe="http://hl7.org/fhir/uv/sql-on-fhir/CodeSystem/LibraryTypesCodes",Le="application/sql;dialect=duckdb";function fe(e){return e.kind==="sqlView"}function je(e){const t=new Map;for(const[n,r]of e.views.entries()){const o=`views[${n}]`;if(typeof r.label!="string"||r.label==="")return`${o}.label must be a non-empty string; it is the table name the SQL references.`;if(typeof r.resource!="string"||r.resource.trim()==="")return`${o}.resource must be a non-empty canonical URL identifying the view.`;const s=t.get(r.resource);if(s!==void 0&&e.views[s].label!==r.label)return`views[${s}] and ${o} share the canonical ${JSON.stringify(r.resource)}; each view needs its own (it is what the Library depends on and what the dependency map is keyed by).`;if(s===void 0&&t.set(r.resource,n),r.kind==="sqlView"){if(typeof r.sql!="string"||r.sql.trim()==="")return`${o}.sql must be a non-empty SQL body.`;if(!Array.isArray(r.dependsOn)||!r.dependsOn.every(i=>typeof i=="string"&&i!==""))return`${o}.dependsOn must be an array of table names (labels) of other views in this composition.`}else{if(r.kind!==void 0&&r.kind!=="viewDefinition")return`${o}.kind must be "viewDefinition" or "sqlView" (got ${JSON.stringify(r.kind)}).`;if(typeof r.viewDefinition!="object"||r.viewDefinition===null||Array.isArray(r.viewDefinition))return`${o}.viewDefinition must be a ViewDefinition object.`}if(r.source!==void 0&&r.source!=="dataset"&&r.source!=="measureReports")return`${o}.source must be "dataset" or "measureReports" (got ${JSON.stringify(r.source)}).`}return e.sql.trim()===""?'"sql" is empty.':null}function Ne(e){const t=new TextEncoder().encode(e);let n="";for(const r of t)n+=String.fromCharCode(r);return btoa(n)}function _e(e,t,n,r,o,s){return{resourceType:"Library",id:e,url:t,name:n,status:"active",type:{coding:[{system:Oe,code:o}]},meta:{profile:[r]},content:[{contentType:Le,data:Ne(s)}]}}function Re(e,t){const n=new Map(t.views.map(r=>[r.label,r]));return{..._e(Me(e.label),e.resource,Be(e.label),Ee,Te,e.sql),relatedArtifact:e.dependsOn.map(r=>{var o;return{type:"depends-on",label:r,resource:((o=n.get(r))==null?void 0:o.resource)??r}})}}function $e(e){const t={..._e(de(e),Pe(e),Je(e),xe,Ae,e.sql),title:e.name,relatedArtifact:e.views.map(n=>({type:"depends-on",label:n.label,resource:n.resource}))};return e.description&&(t.description=e.description),t}function Ce(e){return{...e.viewDefinition,url:e.resource}}function De(e){const t={};for(const n of e.views)t[n.resource]=fe(n)?Re(n,e):Ce(n);return t}function de(e){return e.name.trim().toLowerCase().replace(/[^a-z0-9]+/g,"-").replace(/^-+|-+$/g,"").slice(0,60)||"sqlquery-composition"}function Pe(e){return`https://example.org/SQL/${de(e)}`}function Je(e){return e.name.trim().split(/[^A-Za-z0-9]+/).filter(Boolean).map((r,o)=>o===0?r.charAt(0).toLowerCase()+r.slice(1):r.charAt(0).toUpperCase()+r.slice(1)).join("").slice(0,60)||"SqlqueryComposition"}function Me(e){return(e.replace(/[^A-Za-z0-9]+/g,"-").replace(/^-+|-+$/g,"").toLowerCase()||"sqlview").slice(0,60)}function Be(e){return e.split(/[^A-Za-z0-9]+/).filter(Boolean).map((r,o)=>o===0?r.charAt(0).toLowerCase()+r.slice(1):r.charAt(0).toUpperCase()+r.slice(1)).join("").slice(0,60)||"SqlView"}function B(e){return JSON.stringify(z(e))}function z(e){if(e===null||typeof e!="object")return e;if(Array.isArray(e))return e.map(z);const t=Object.create(null);for(const n of Object.keys(e).sort()){const r=e[n];r!==void 0&&(t[n]=z(r))}return t}function I(e){return typeof e=="object"&&e!==null&&!Array.isArray(e)}function Ie(e){return I(e)&&e.resourceType!=="Library"&&"select"in e&&"resource"in e}function Qe(e){return I(e)&&e.resourceType==="Library"}function me(e,t,n,r,o){if(t===void 0)return{ok:!1,reason:`no dependency supplied for ${String(e.resource)}`};if(Ie(t)){const s=r[String(e.resource)];return typeof s!="string"?{ok:!1,reason:`no source table mapped for ${String(e.resource)}`}:{ok:!0,key:B(["vd",e.label,e.resource,s,t])}}if(Qe(t)){if(o.includes(String(e.resource)))return{ok:!1,reason:`dependency walk revisited ${String(e.resource)}`};const s=t.relatedArtifact??[];if(!Array.isArray(s))return{ok:!1,reason:`relatedArtifact of ${String(e.resource)} is not an array`};const i=[];for(const c of s){if(!I(c)||typeof c.label!="string"||typeof c.resource!="string")return{ok:!1,reason:`a relatedArtifact of ${String(e.resource)} has no label/resource`};const p=me(c,n[c.resource],n,r,[...o,String(e.resource)]);if(!p.ok)return p;i.push(p.key)}return{ok:!0,key:B(["sv",e.label,e.resource,t,i])}}return{ok:!1,reason:`unrecognised dependency shape for ${String(e.resource)}`}}function Ve(e,t,n,r){const o=e.parameter;if(Array.isArray(o)&&o.length>0)return{ok:!1,reason:"the Library declares parameters"};const s=e.relatedArtifact??[];if(!Array.isArray(s))return{ok:!1,reason:"relatedArtifact is not an array"};const i=new Set,c=[];for(const u of s){if(!I(u)||typeof u.label!="string"||typeof u.resource!="string")return{ok:!1,reason:"a relatedArtifact has no label/resource"};if(i.has(u.label))return{ok:!1,reason:`two relatedArtifact entries share the label ${u.label}`};i.add(u.label);const _=me(u,t[u.resource],t,n,[]);if(!_.ok)return _;c.push(r+B(["block",_.key]))}const{relatedArtifact:p,...a}=e;return{ok:!0,blockKeys:c,queryKey:r+B(["query",a])}}const Fe=64;class Ue{constructor(t=Fe){this.bound=t,this.namespace=null,this.entries=new Map,this.engineMap=new Map}bind(t){this.namespace!==t&&(this.namespace=t,this.entries.clear(),this.engineMap.clear())}currentNamespace(){return this.namespace}get size(){return this.entries.size}getBlock(t){const n=this.touch(t);return n&&"views"in n?n:void 0}putBlock(t,n){this.put(t,{key:t,views:V(n)})}getQuery(t){const n=this.touch(t);return n&&"sql"in n?n:void 0}putQuery(t){this.put(t.key,{key:t.key,sql:t.sql,lint:V(t.lint)})}touch(t){const n=this.entries.get(t);if(n)return this.entries.delete(t),this.entries.set(t,n),V(n)}put(t,n){for(this.entries.delete(t),this.entries.set(t,n);this.entries.size>this.bound;){const r=this.entries.keys().next();if(r.done)return;this.entries.delete(r.value)}}engineGet(t,n){var r;return(r=this.engineMap.get(t))==null?void 0:r.get(ee(n))}engineSet(t,n){const r=this.engineMap.get(t)??new Map;for(const[o,s]of r)s.createSql!==n.createSql&&r.delete(o);r.set(ee(n.blockKey),{...n}),this.engineMap.set(t,r)}engineDelete(t){this.engineMap.delete(t)}*engineEntries(){for(const[t,n]of this.engineMap)for(const r of n.values())yield[t,r]}}function ee(e){return e??"\0uncacheable"}function V(e){return JSON.parse(JSON.stringify(e))}const Ke=`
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
`,ze=`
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
`,Ye=`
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
`,He=`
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
`;function te(e){return{__lib_json:JSON.stringify(e.library),__deps_json:JSON.stringify(e.deps),__tables_json:JSON.stringify(e.tables)}}function We(e){const t=(n,r)=>{let o;try{o=JSON.parse(e(n,r))}catch(i){return Promise.reject({error_type:"PlannerUnavailable",diagnostic:{code:"evaluation_error",message:String(i instanceof Error?i.message:i)}})}const s=o;return s.ok?Promise.resolve(s.plan):Promise.reject({error_type:String(s.error_type),diagnostic:s.diagnostic})};return{parts:(n,r)=>t(Ke,{...te(r),__parts_json:JSON.stringify(n)}),full:n=>t(ze,te(n)),wrapCreateFailure:async(n,r,o)=>JSON.parse(e(Ye,{__label:n,__resource:r,__message:o}))}}function Ze(e){try{return JSON.parse(e(He,{}))}catch(t){return{ok:!1,reason:String(t instanceof Error?t.message:t),version:null}}}function re(e,t){return e?{...e}:{code:"evaluation_error",message:t}}function Ge(e,t){return typeof e=="object"&&e!==null&&"diagnostic"in e&&"error_type"in e?e:{error_type:t,diagnostic:{code:"evaluation_error",message:e instanceof Error?e.message:String(e)}}}function P(e){return e instanceof Error?e.message:String(e)}async function Xe(e){var X;const{stop_after:t,composition_id:n,library:r,deps:o,tables:s,cache:i,planner:c}=e,p=`${e.wheelTag}‖${e.engine_generation}`;i.bind(p);const a={schema:1,ok:!0,stop_after:t,steps:{generate:{status:"not_run",views:[],sql:null,lint:[],reused:[],regenerated:[],query_reused:!1,failed:null},create:{status:"not_run",created:[],reused:[],created_labels:[],dropped:[],create_statements:0,failed:null},execute:{status:"not_run"}},cache:{first_run:!0,mode:"full",planner_calls:0,wheel:e.wheelTag,engine_generation:e.engine_generation},diagnostics:[]},{generate:u,create:_,execute:f}=a.steps,m={library:r,deps:o,tables:s};let g=[],d,O,A=[];const b=Ve(r,o,s,p),L=(Array.isArray(r.relatedArtifact)?r.relatedArtifact:[]).map(l=>String(l==null?void 0:l.label));try{if(b.ok){const l=b.blockKeys.map(w=>i.getBlock(w)),h=i.getQuery(b.queryKey),x=l.map((w,q)=>w===void 0?q:-1).filter(w=>w>=0);let k=null;if(x.length>0||!h){const w=[...x];h||w.push("query"),k=await c.parts(w,m),a.cache.planner_calls+=1;const q=x.map(E=>({key:b.blockKeys[E],views:[]})),Q=new Map(x.map((E,we)=>[E,q[we]]));for(const E of k.views)Q.get(E.root_index).views.push(E);for(const E of q)i.putBlock(E.key,E.views);!h&&k.sql!==void 0&&i.putQuery({key:b.queryKey,sql:k.sql,lint:k.lint??[]})}g=b.blockKeys.flatMap(w=>{var q;return(((q=i.getBlock(w))==null?void 0:q.views)??[]).map(Q=>({view:Q,blockKey:w}))});const N=i.getQuery(b.queryKey);d=N.sql,O=N.lint,u.reused=L.filter((w,q)=>l[q]!==void 0),u.regenerated=L.filter((w,q)=>l[q]===void 0),u.query_reused=h!==void 0,a.cache.mode=k===null?"all-cached":u.reused.length===0?"full":"partial",a.cache.first_run=u.reused.length===0&&!u.query_reused}else{a.cache.mode="uncacheable",a.cache.first_run=!0,u.regenerated=L;const l=await c.full(m);a.cache.planner_calls+=1,g=l.views.map(h=>({view:h,blockKey:null})),d=l.sql,O=l.lint}}catch(l){const h=Ge(l,"PlannerFailure");return u.status="failed",u.failed={error_type:h.error_type},a.ok=!1,a.diagnostics.push(re(h.diagnostic,"the planner failed")),a}if(u.status="ok",u.views=g.map(({view:l})=>({label:l.label,resource:l.resource,create_sql:l.create_sql})),u.sql=d,u.lint=O.map(e.lintToDiagnostic),a.diagnostics.push(...u.lint),A=g.map(({view:l})=>l.label),a.sql=[...g.map(({view:l})=>l.create_sql),d].join(`;

`),t==="generate")return a;const j=e.engine;if(!j)throw new Error(`stop_after "${t}" needs an engine`);try{await((X=e.stage)==null?void 0:X.call(e))}catch(l){return _.status="failed",_.failed={label:null,resource:null,error_type:"StagingError"},a.ok=!1,a.diagnostics.push({code:"evaluation_error",severity:"error",message:P(l)}),a}const ge=new Set(A),G=new Set;for(const[l,h]of i.engineEntries())if(!(h.compositionId!==n||ge.has(l)||G.has(l))){G.add(l);try{await j.exec(h.dropSql),i.engineDelete(l),_.dropped.push(l)}catch(x){a.diagnostics.push({code:"compose_retired_view",severity:"warning",message:`Could not drop the retired view "${l}" (${P(x)}); it will be retried on the next run.`})}}_.status="ok";for(const{view:l,blockKey:h}of g){const x=i.engineGet(l.label,h);if(x&&h!==null&&x.createSql===l.create_sql)try{_.created.push({label:l.label,columns:await j.probeColumns(l.columns_sql)}),_.reused.includes(l.label)||_.reused.push(l.label);continue}catch{}try{await j.exec(l.create_sql);const k=await j.probeColumns(l.columns_sql);i.engineSet(l.label,{blockKey:h,compositionId:n,dropSql:l.drop_sql,createSql:l.create_sql}),_.created.push({label:l.label,columns:k}),_.created_labels.push(l.label),_.create_statements+=1}catch(k){const N=await c.wrapCreateFailure(l.label,l.resource,P(k));return _.status="failed",_.failed={label:l.label,resource:l.resource,error_type:N.error_type},a.ok=!1,a.diagnostics.push(re(N.diagnostic,"the view could not be created")),a}}if(t==="create")return a;try{const l=await j.query(d);f.status="ok",f.columns=l.columns,f.row_count=l.rows.length,a.columns=l.columns,a.rows=l.rows}catch(l){f.status="failed",a.ok=!1,a.diagnostics.push({code:"evaluation_error",severity:"error",message:P(l)})}return a}function et(e){return{schema:1,ok:!1,stop_after:e.stop_after,steps:{generate:{status:"failed",views:[],sql:null,lint:[],reused:[],regenerated:[],query_reused:!1,failed:{error_type:e.error_type}},create:{status:"not_run",created:[],reused:[],created_labels:[],dropped:[],create_statements:0,failed:null},execute:{status:"not_run"}},cache:{first_run:!0,mode:"uncacheable",planner_calls:0,wheel:e.wheel,engine_generation:e.engine_generation},...e.reports?{reports:e.reports}:{},diagnostics:[{code:e.code,severity:"error",message:e.message}]}}const ne="https://cdn.jsdelivr.net/pyodide/v0.27.7/full/";let y=null,W=!1,Y="";const tt=new Ue;let F=null;const $=[];function rt(){W=!0;for(const e of $)e();$.length=0}async function Z(){W||await new Promise(e=>$.push(e))}self.onmessage=async e=>{const t=e.data;try{const n=await nt(t);self.postMessage(n)}catch(n){self.postMessage({id:t.id,type:t.type,ok:!1,error:n instanceof Error?n.message:String(n)})}};async function nt(e){switch(e.type){case"boot":return ft();default:await Z()}switch(e.type){case"parse_cql":return v(e,"parse_cql",{text:e.text,include_ast:e.include_ast===!0});case"compare_evidence":return v(e,"compare_evidence",{baseline:e.baseline,current:e.current,output_columns:e.output_columns??null});case"translate_cql":return v(e,"translate_cql",{libraries:e.libraries,main:e.main,audit_mode:e.audit_mode??"none",patient_ids:e.patient_ids??null});case"fhirpath_eval":return v(e,"fhirpath_eval",{path:e.path,resource:e.resource});case"validate_resource":return v(e,"validate_resource",{resource:e.resource});case"resource_schema":return v(e,"resource_schema",{resource_type:e.resource_type});case"resource_schema_tree":return v(e,"resource_schema_tree",{resource_type:e.resource_type,depth:e.depth??null});case"load_dataset":return v(e,"load_dataset",{dataset:e.dataset});case"measure_from_definitions":return v(e,"measure_from_definitions",{libraries:e.libraries,main:e.main,mapping:e.mapping??null,library_urls:e.library_urls??null});case"dependency_closure":return v(e,"dependency_closure",{libraries:e.libraries,main:e.main});case"measure_population_map":return v(e,"measure_population_map",{measure:e.measure});case"measure_report_from_rows":return v(e,"measure_report_from_rows",{measure:e.measure,rows:e.rows,columns:e.columns,period_start:e.period_start??null,period_end:e.period_end??null});case"rows_from_measure_reports":return v(e,"rows_from_measure_reports",{reports:e.reports,population_codes:e.population_codes??null});case"flatten_view":{const t=await it(e.view_definition);if(!t.ok)return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify({schema:1,ok:!1,diagnostics:t.diagnostics})};const n=await pt(t.sql,e.resources);return{id:e.id,type:e.type,ok:!0,envelope:n}}case"compose_sqlquery":{const t=await ct(e.compose,e.measure_reports,e.stop_after,e.composition_id);return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify(t)}}case"evaluate_snippet":return await ot(e);case"evaluate_library":case"run_tests":case"explain_patient":return await ye(e)}}async function ot(e){var _;const t=e.snippet.trim();if(!t)return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify({schema:1,ok:!1,diagnostics:[{code:"input_error",message:"snippet must be a non-empty string"}]})};const n=(((_=t.match(/^[A-Za-z]+/))==null?void 0:_[0])??"").toLowerCase(),r=new Set(["define","valueset","codesystem","code","parameter","context","using","include"]),o=n==="library",s=r.has(n);let i,c,p=0;if(o)i=t,c=void 0;else if(s){const f=/^\s*define\b/m.exec(e.main.text),d=(f?e.main.text.slice(0,f.index):e.main.text).split(`
`).filter(O=>{var L;const A=(((L=O.match(/^\s*([A-Za-z]+)/))==null?void 0:L[1])??"").toLowerCase();if(!r.has(A))return!0;if(A==="using")return!/^\s*using\b/m.test(t);const b=O.match(/"([^"]+)"|^\s*[A-Za-z]+\s+([A-Za-z][\w-]*)/),C=(b==null?void 0:b[1])??(b==null?void 0:b[2]);return C?!new RegExp(`\\b${A}\\s+"${C}"|\\b${A}\\s+${C}\\b`).test(t):!0}).join(`
`);p=(d.match(/\n/g)??[]).length,i=`${d}${t}
`,c=void 0}else p=(e.main.text.match(/\n/g)??[]).length+(e.main.text.endsWith(`
`)?1:2),i=`${e.main.text}
define "__snippet__":
  (${t})
`,c={snippet:"__snippet__"};const a={...e.main,text:i},u=await ye({...e,type:"evaluate_library",main:a,output_columns:c,emit_sql:!0});try{const f=JSON.parse(u.envelope);if(f.cql=i,p>0){const m=t.split(`
`).length;for(const g of f.diagnostics??[]){const d=g.location;d&&(d.start_line!=null&&d.start_line>=p&&(d.start_line=Math.min(d.start_line-p,m)),d.end_line!=null&&d.end_line>=p&&(d.end_line=Math.min(d.end_line-p,m)))}}return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify(f)}}catch{return{id:e.id,type:e.type,ok:!0,envelope:u.envelope}}}async function v(e,t,n){var o;if(t==="load_dataset"){const s=n.dataset;await he(s);const i=((o=s.resources)==null?void 0:o.length)??0,c={};for(const a of s.resources??[]){const u=a.resourceType??"Unknown";c[u]=(c[u]??0)+1}const p=JSON.stringify({schema:1,ok:!0,resource_counts:c,total:i});return{id:e.id,type:t,ok:!0,envelope:p}}y.globals.set("_op_name",t),y.globals.set("__cleanroom_args",JSON.stringify(n));const r=y.runPython(`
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
`);return{id:e.id,type:t,ok:!0,envelope:r}}async function ye(e){var p,a;const t=e.type==="explain_patient",n={libraries:e.libraries,main:e.main,audit_mode:t?"full":"population",patient_ids:t?[e.patient_id]:null,output_columns:e.output_columns??null,parameters:e.parameters??null};y.globals.set("__cleanroom_args",JSON.stringify(n)),y.globals.set("_op_name","translate_cql");const r=y.runPython(`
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
`),o=JSON.parse(r);if(!o.ok)return{id:e.id,type:e.type,ok:!0,envelope:r};const s=e.dataset;s&&((p=s.resources)!=null&&p.length||(a=s.valueset_resources)!=null&&a.length)&&await he(s);const i={capability:e.type,library:e.main.name,sql:o.sql,column_types:o.column_types,tests:e.type==="run_tests"?e.tests:null,patient_id:e.type==="explain_patient"?e.patient_id:null,output_columns:e.output_columns??null,emit_sql:e.type==="evaluate_library"&&e.emit_sql===!0},c=await ae(i);return{id:e.id,type:e.type,ok:!0,envelope:c}}async function he(e){var n;const t=[];for(const r of e.resources??[]){const o=typeof r.resourceType=="string"?r.resourceType:null,s=typeof r.id=="string"?r.id:null;if(s!==null&&!/^[A-Za-z0-9-.]{1,64}$/.test(s)){console.warn("[loadIntoDuckDB] excluded resource with invalid FHIR id:",JSON.stringify(s).slice(0,80),"resourceType:",o);continue}t.push({patient_ref:o==="Patient"?s:st(r),resourceType:o??"",id:s,resource:JSON.stringify(r)})}if(await T(),t.length){const r=["DELETE FROM resources",`
      INSERT INTO resources (patient_ref, resourceType, id, resource)
      SELECT patient_ref, resourceType, id, resource FROM (
        SELECT * FROM (VALUES ${t.map(o=>`(${oe(o.patient_ref)}, ${H(o.resourceType)}, ${oe(o.id)}, ${H(String(o.resource))})`).join(", ")})
      ) AS t(patient_ref, resourceType, id, resource)
      `];for(const o of r)try{await S(o)}catch(s){throw console.error("[loadIntoDuckDB] statement failed:",String(s),"| sql:",JSON.stringify(o.slice(0,300))),s}}if((n=e.valueset_resources)!=null&&n.length){const{valuesetToRows:r,seedValuesetCache:o}=await import("./valuesetBridge-CCgFbLYo.js"),{rows:s,warnings:i}=r(e.valueset_resources);for(const c of i)console.warn("[valuesetBridge]",c);await o(s,S)}}function st(e){const t=e.subject??e.patient;if(!t||typeof t!="object")return null;const n=t.reference;if(typeof n!="string")return null;const r=n.split("/").filter(Boolean);return r.length>=2&&r[r.length-2]==="Patient"?r[r.length-1]:null}function H(e){return e===null?"NULL":`'${e.replace(/'/g,"''")}'`}function oe(e){return H(e)}async function S(e){return(await Promise.resolve().then(function(){return ke})).runRaw(e)}async function it(e){await Z(),y.globals.set("__vd_json",JSON.stringify(e));const t=y.runPython(`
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
`);return JSON.parse(t)}const J="__cleanroom_compose_reports",at="resources",be=(e,t)=>{for(const[n,r]of Object.entries(t))y.globals.set(n,r);return y.runPython(e)},lt={async exec(e){await S(e)},async probeColumns(e){return(await S(e)).schema.fields.map(n=>n.name)},async query(e){const t=await S(e),n=t.schema.fields.map(o=>o.name),r=await t.toArray();return{columns:n,rows:r.map(o=>{const s={};for(const i of n)s[i]=o[i]===void 0?null:o[i];return JSON.parse(JSON.stringify(s,ut))})}}};function se(){return`7f48633ee072‖${Y}`}async function ct(e,t,n,r){const o=(f,m,g,d)=>et({stop_after:n,wheel:se(),engine_generation:U(),error_type:f,code:m,message:g,reports:d}),s=je(e);if(s)return o("ComposeDocumentInvalid","compose_invalid",s);const i=ve(t);if(typeof i=="string")return o("ComposeRequestInvalid","compose_request_invalid",i);const c={};for(const[f,m]of e.views.entries()){if(!fe(m)&&m.source===void 0)return o("ComposeSourceMissing","compose_invalid",`views[${f}] ("${m.label}") must say which table it reads: source "dataset" (the loaded resources) or "measureReports" (the CQL output).`);c[m.resource]=m.source==="measureReports"?J:at}const p=e.views.some(f=>f.source==="measureReports");if(p&&!i.provenance)return o("MeasureReportsMissing","measure_reports_missing","No MeasureReports in this session — evaluate the measure first. (A view of this composition reads them; an empty table is never staged in their place.)",{missing:!0,stale:!1});await Z();const a=i.provenance,u=a?i.reports:[],_=await Xe({stop_after:n,composition_id:r,library:$e(e),deps:De(e),tables:c,cache:tt,wheelTag:se(),engine_generation:U(),planner:We(be),engine:lt,stage:async()=>{if(!p)return;if(await T(),await S(`CREATE OR REPLACE TEMP TABLE ${J} (resource JSON)`),u.length===0){await S(`INSERT INTO ${J} SELECT NULL WHERE false`);return}const f=150;for(let m=0;m<u.length;m+=f){const g=u.slice(m,m+f).map(d=>`('${JSON.stringify(d).replace(/'/g,"''")}')`).join(", ");await S(`INSERT INTO ${J} VALUES ${g}`)}},lintToDiagnostic:f=>({code:"unsupported_feature",severity:"warning",message:`${f.message} (line ${f.line}: ${f.excerpt})`,detail:`lint:${f.code}`,location:{start_line:f.line,start_column:0,end_line:f.line}})});return p&&a&&(_.reports={missing:!1,stale:a.stale,evaluated_at:a.evaluated_at}),_}function ut(e,t){return typeof t=="bigint"?t.toString():t}async function pt(e,t){await T();const n=t.map(s=>`('${JSON.stringify(s).replace(/'/g,"''")}')`).join(", "),r=["CREATE OR REPLACE TEMP TABLE __cleanroom_flatten_src (resource JSON)",n?`INSERT INTO __cleanroom_flatten_src VALUES ${n}`:"INSERT INTO __cleanroom_flatten_src SELECT NULL WHERE false"],o={schema:1,ok:!0};try{for(const a of r)await S(a);const s=await S(e),i=s.schema.fields.map(a=>a.name),p=(await s.toArray()).map(a=>{const u={};for(const _ of i)u[_]=a[_]===void 0?null:a[_];return u});o.sql=e,o.columns=i,o.rows=JSON.parse(JSON.stringify(p))}catch(s){o.ok=!1,o.diagnostics=[{code:"evaluation_error",severity:"error",message:String(s instanceof Error?s.message:s)}]}finally{try{await S("DROP TABLE IF EXISTS __cleanroom_flatten_src")}catch{}}return JSON.stringify(o)}async function ft(){if(W)return{id:0,type:"boot",ok:!0};F=null;const e=Date.now();try{const{loadPyodide:t}=await import(`${ne}pyodide.mjs`);y=await t({indexURL:ne}),await y.loadPackage(["micropip","duckdb","orjson","pyarrow"]);const n=new URL("./fhir4ds_v2-0.0.28-py3-none-any.whl?v=7f48633ee072",import.meta.url).href;y.globals.set("__wheel_url__",n),await y.runPythonAsync(`
import micropip, json

await micropip.install([
    "antlr4-python3-runtime>=4.10",
    "python-dateutil>=2.8",
])
await micropip.install(__wheel_url__, deps=False)
`),y.runPython(`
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
`),Y=y.runPython("__wheel_version__");const r=Ze(be);return y.runPython(`
from fhir4ds import operations as _ops
_v = _ops.validate_resource({"resourceType": "Patient", "id": "boot-check"})
assert _v.valid is True, "validate_resource boot smoke failed"
_s = _ops.resource_schema("Patient")
assert _s.ok and any(f["name"] == "gender" for f in _s.fields), \\
    "resource_schema boot smoke failed"
_t = _ops.resource_schema_tree("Observation")
assert _t.ok and any(c["name"] == "valueQuantity" for c in _t.root["children"]), \\
    "resource_schema_tree boot smoke failed"
`),await T(),rt(),{id:0,type:"boot",ok:!0,wheelVersion:Y,bootMs:Date.now()-e,capabilities:{compose:r}}}catch(t){F=t instanceof Error?t.message:String(t);for(const n of $)n();return $.length=0,{id:0,type:"boot",ok:!1,error:F}}}
