const ue="__vd_src",pe="http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery",fe="http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLView",de="sql-query",_e="sql-view",me="http://hl7.org/fhir/uv/sql-on-fhir/CodeSystem/LibraryTypesCodes",ye="application/sql;dialect=duckdb";function he(e){if(typeof e!="object"||e===null)return!1;const t=e;return t.compose===1&&Array.isArray(t.views)&&typeof t.sql=="string"}function ge(e){return e.kind==="sqlView"}function be(e){const t=new Map;for(const[n,r]of e.views.entries()){const s=`views[${n}]`;if(typeof r.label!="string"||r.label==="")return`${s}.label must be a non-empty string; it is the table name the SQL references.`;if(typeof r.resource!="string"||r.resource.trim()==="")return`${s}.resource must be a non-empty canonical URL identifying the view.`;const i=t.get(r.resource);if(i!==void 0&&e.views[i].label!==r.label)return`views[${i}] and ${s} share the canonical ${JSON.stringify(r.resource)}; each view needs its own (it is what the Library depends on and what the dependency map is keyed by).`;if(i===void 0&&t.set(r.resource,n),r.kind==="sqlView"){if(typeof r.sql!="string"||r.sql.trim()==="")return`${s}.sql must be a non-empty SQL body.`;if(!Array.isArray(r.dependsOn)||!r.dependsOn.every(a=>typeof a=="string"&&a!==""))return`${s}.dependsOn must be an array of table names (labels) of other views in this composition.`}else{if(r.kind!==void 0&&r.kind!=="viewDefinition")return`${s}.kind must be "viewDefinition" or "sqlView" (got ${JSON.stringify(r.kind)}).`;if(typeof r.viewDefinition!="object"||r.viewDefinition===null||Array.isArray(r.viewDefinition))return`${s}.viewDefinition must be a ViewDefinition object.`}if(r.source!==void 0&&r.source!=="dataset"&&r.source!=="measureReports")return`${s}.source must be "dataset" or "measureReports" (got ${JSON.stringify(r.source)}).`}return e.sql.trim()===""?'"sql" is empty.':null}function we(e){const t=new TextEncoder().encode(e);let n="";for(const r of t)n+=String.fromCharCode(r);return btoa(n)}function re(e,t,n,r,s,i){return{resourceType:"Library",id:e,url:t,name:n,status:"active",type:{coding:[{system:me,code:s}]},meta:{profile:[r]},content:[{contentType:ye,data:we(i)}]}}function ve(e,t){const n=new Map(t.views.map(r=>[r.label,r]));return{...re(Ae(e.label),e.resource,xe(e.label),fe,_e,e.sql),relatedArtifact:e.dependsOn.map(r=>{var s;return{type:"depends-on",label:r,resource:((s=n.get(r))==null?void 0:s.resource)??r}})}}function qe(e){const t={...re(ne(e),je(e),Ee(e),pe,de,e.sql),title:e.name,relatedArtifact:e.views.map(n=>({type:"depends-on",label:n.label,resource:n.resource}))};return e.description&&(t.description=e.description),t}function Se(e){return{...e.viewDefinition,url:e.resource}}function ke(e){const t={};for(const n of e.views)t[n.resource]=ge(n)?ve(n,e):Se(n);return t}function ne(e){return e.name.trim().toLowerCase().replace(/[^a-z0-9]+/g,"-").replace(/^-+|-+$/g,"").slice(0,60)||"sqlquery-composition"}function je(e){return`https://example.org/SQL/${ne(e)}`}function Ee(e){return e.name.trim().split(/[^A-Za-z0-9]+/).filter(Boolean).map((r,s)=>s===0?r.charAt(0).toLowerCase()+r.slice(1):r.charAt(0).toUpperCase()+r.slice(1)).join("").slice(0,60)||"SqlqueryComposition"}function Ae(e){return(e.replace(/[^A-Za-z0-9]+/g,"-").replace(/^-+|-+$/g,"").toLowerCase()||"sqlview").slice(0,60)}function xe(e){return e.split(/[^A-Za-z0-9]+/).filter(Boolean).map((r,s)=>s===0?r.charAt(0).toLowerCase()+r.slice(1):r.charAt(0).toUpperCase()+r.slice(1)).join("").slice(0,60)||"SqlView"}let J=null,O=null,se=0;function V(){return se}async function B(e){J||(O||(O=(async()=>{const{createDuckDBConnection:t}=await import("./duckdb-wasm-C54ikRze.js"),{conn:n}=await t(e);J={conn:n},se+=1})().catch(t=>{throw O=null,t})),await O)}async function h(e){return await B(),J.conn.query(e)}function E(e,t){if(e==null)return null;const n=typeof e;if(n==="bigint"){if(t!==void 0&&t>0)return Number(e)/Math.pow(10,t);const r=Number(e);return Number.isSafeInteger(r)?r:e.toString()}if(n==="number"||n==="boolean"||n==="string")return e;if(Array.isArray(e))return e.map(r=>E(r));if(n==="object"){if(typeof e.toArray=="function")return E(e.toArray());const r=String(e);if(/^-?\d+(?:\.\d+)?$/.test(r)){const i=Number(r);return t!==void 0&&t>0?i/Math.pow(10,t):i}const s={};for(const[i,a]of Object.entries(e))typeof a!="function"&&(s[i]=E(a));return s}return String(e)}async function F(e){var a,p;const t=await h(e),n=t.schema.fields.map(l=>l.name),r={};for(const l of t.schema.fields)r[l.name]=((a=l.type)==null?void 0:a.typeId)===7?l.scale??((p=l.type)==null?void 0:p.scale):void 0;const i=(await t.toArray()).map(l=>{const c={};for(const u of n)c[u]=E(l[u]===void 0?null:l[u],r[u]);return c});return{columns:n,rows:i}}function K(e){const t=["CREATE OR REPLACE TEMP TABLE __vd_src (resource JSON)"];if(e.length===0)t.push("INSERT INTO __vd_src SELECT NULL WHERE false");else for(let r=0;r<e.length;r+=150){const s=e.slice(r,r+150).map(i=>`('${JSON.stringify(i).replace(/'/g,"''")}')`).join(", ");t.push(`INSERT INTO __vd_src VALUES ${s}`)}return t}async function C(e,t,n=[],r){await B();const s={schema:1,ok:!0};try{for(const p of K(t))await h(p);for(const p of n)await h(p);if(r){const p=await r();for(const l of p)await h(l)}const{columns:i,rows:a}=await F(e);s.sql=e,s.columns=i,s.rows=a}catch(i){s.ok=!1,s.diagnostics=[{code:"evaluation_error",severity:"error",message:String(i instanceof Error?i.message:i)}]}return s}var Le=Object.freeze({__proto__:null,engineGeneration:V,initDuckDB:B,jsonSafe:E,queryTable:F,runRaw:h,srcStagingStatements:K,stageAndRunFlat:C});function T(e){return JSON.stringify(M(e))}function M(e){if(e===null||typeof e!="object")return e;if(Array.isArray(e))return e.map(M);const t=Object.create(null);for(const n of Object.keys(e).sort()){const r=e[n];r!==void 0&&(t[n]=M(r))}return t}function P(e){return typeof e=="object"&&e!==null&&!Array.isArray(e)}function Oe(e){return P(e)&&e.resourceType!=="Library"&&"select"in e&&"resource"in e}function Ne(e){return P(e)&&e.resourceType==="Library"}function oe(e,t,n,r,s){if(t===void 0)return{ok:!1,reason:`no dependency supplied for ${String(e.resource)}`};if(Oe(t)){const i=r[String(e.resource)];return typeof i!="string"?{ok:!1,reason:`no source table mapped for ${String(e.resource)}`}:{ok:!0,key:T(["vd",e.label,e.resource,i,t])}}if(Ne(t)){if(s.includes(String(e.resource)))return{ok:!1,reason:`dependency walk revisited ${String(e.resource)}`};const i=t.relatedArtifact??[];if(!Array.isArray(i))return{ok:!1,reason:`relatedArtifact of ${String(e.resource)} is not an array`};const a=[];for(const p of i){if(!P(p)||typeof p.label!="string"||typeof p.resource!="string")return{ok:!1,reason:`a relatedArtifact of ${String(e.resource)} has no label/resource`};const l=oe(p,n[p.resource],n,r,[...s,String(e.resource)]);if(!l.ok)return l;a.push(l.key)}return{ok:!0,key:T(["sv",e.label,e.resource,t,a])}}return{ok:!1,reason:`unrecognised dependency shape for ${String(e.resource)}`}}function Ce(e,t,n,r){const s=e.parameter;if(Array.isArray(s)&&s.length>0)return{ok:!1,reason:"the Library declares parameters"};const i=e.relatedArtifact??[];if(!Array.isArray(i))return{ok:!1,reason:"relatedArtifact is not an array"};const a=new Set,p=[];for(const u of i){if(!P(u)||typeof u.label!="string"||typeof u.resource!="string")return{ok:!1,reason:"a relatedArtifact has no label/resource"};if(a.has(u.label))return{ok:!1,reason:`two relatedArtifact entries share the label ${u.label}`};a.add(u.label);const d=oe(u,t[u.resource],t,n,[]);if(!d.ok)return d;p.push(r+T(["block",d.key]))}const{relatedArtifact:l,...c}=e;return{ok:!0,blockKeys:p,queryKey:r+T(["query",c])}}const Te=64;class Pe{constructor(t=Te){this.bound=t,this.namespace=null,this.entries=new Map,this.engineMap=new Map}bind(t){this.namespace!==t&&(this.namespace=t,this.entries.clear(),this.engineMap.clear())}currentNamespace(){return this.namespace}get size(){return this.entries.size}getBlock(t){const n=this.touch(t);return n&&"views"in n?n:void 0}putBlock(t,n){this.put(t,{key:t,views:I(n)})}getQuery(t){const n=this.touch(t);return n&&"sql"in n?n:void 0}putQuery(t){this.put(t.key,{key:t.key,sql:t.sql,lint:I(t.lint)})}touch(t){const n=this.entries.get(t);if(n)return this.entries.delete(t),this.entries.set(t,n),I(n)}put(t,n){for(this.entries.delete(t),this.entries.set(t,n);this.entries.size>this.bound;){const r=this.entries.keys().next();if(r.done)return;this.entries.delete(r.value)}}engineGet(t,n){var r;return(r=this.engineMap.get(t))==null?void 0:r.get(H(n))}engineSet(t,n){const r=this.engineMap.get(t)??new Map;for(const[s,i]of r)i.createSql!==n.createSql&&r.delete(s);r.set(H(n.blockKey),{...n}),this.engineMap.set(t,r)}engineDelete(t){this.engineMap.delete(t)}*engineEntries(){for(const[t,n]of this.engineMap)for(const r of n.values())yield[t,r]}}function H(e){return e??"\0uncacheable"}function I(e){return JSON.parse(JSON.stringify(e))}const De=`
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
`,$e=`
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
`,Re=`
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
`,Ie=`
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
`;function Z(e){return{__lib_json:JSON.stringify(e.library),__deps_json:JSON.stringify(e.deps),__tables_json:JSON.stringify(e.tables)}}function Je(e){const t=(n,r)=>{let s;try{s=JSON.parse(e(n,r))}catch(a){return Promise.reject({error_type:"PlannerUnavailable",diagnostic:{code:"evaluation_error",message:String(a instanceof Error?a.message:a)}})}const i=s;return i.ok?Promise.resolve(i.plan):Promise.reject({error_type:String(i.error_type),diagnostic:i.diagnostic})};return{parts:(n,r)=>t(De,{...Z(r),__parts_json:JSON.stringify(n)}),full:n=>t($e,Z(n)),wrapCreateFailure:async(n,r,s)=>JSON.parse(e(Re,{__label:n,__resource:r,__message:s}))}}function Me(e){try{return JSON.parse(e(Ie,{}))}catch(t){return{ok:!1,reason:String(t instanceof Error?t.message:t),version:null}}}function X(e,t){return e?{...e}:{code:"evaluation_error",message:t}}function Qe(e,t){return typeof e=="object"&&e!==null&&"diagnostic"in e&&"error_type"in e?e:{error_type:t,diagnostic:{code:"evaluation_error",message:e instanceof Error?e.message:String(e)}}}function N(e){return e instanceof Error?e.message:String(e)}async function Ve(e){var W;const{stop_after:t,composition_id:n,library:r,deps:s,tables:i,cache:a,planner:p}=e,l=`${e.wheelTag}‖${e.engine_generation}`;a.bind(l);const c={schema:1,ok:!0,stop_after:t,steps:{generate:{status:"not_run",views:[],sql:null,lint:[],reused:[],regenerated:[],query_reused:!1,failed:null},create:{status:"not_run",created:[],reused:[],created_labels:[],dropped:[],create_statements:0,failed:null},execute:{status:"not_run"}},cache:{first_run:!0,mode:"full",planner_calls:0,wheel:e.wheelTag,engine_generation:e.engine_generation},diagnostics:[]},{generate:u,create:d,execute:L}=c.steps,Y={library:r,deps:s,tables:i};let q=[],k,D,z=[];const v=Ce(r,s,i,l),$=(Array.isArray(r.relatedArtifact)?r.relatedArtifact:[]).map(o=>String(o==null?void 0:o.label));try{if(v.ok){const o=v.blockKeys.map(m=>a.getBlock(m)),_=a.getQuery(v.queryKey),b=o.map((m,y)=>m===void 0?y:-1).filter(m=>m>=0);let g=null;if(b.length>0||!_){const m=[...b];_||m.push("query"),g=await p.parts(m,Y),c.cache.planner_calls+=1;const y=b.map(w=>({key:v.blockKeys[w],views:[]})),R=new Map(b.map((w,ce)=>[w,y[ce]]));for(const w of g.views)R.get(w.root_index).views.push(w);for(const w of y)a.putBlock(w.key,w.views);!_&&g.sql!==void 0&&a.putQuery({key:v.queryKey,sql:g.sql,lint:g.lint??[]})}q=v.blockKeys.flatMap(m=>{var y;return(((y=a.getBlock(m))==null?void 0:y.views)??[]).map(R=>({view:R,blockKey:m}))});const j=a.getQuery(v.queryKey);k=j.sql,D=j.lint,u.reused=$.filter((m,y)=>o[y]!==void 0),u.regenerated=$.filter((m,y)=>o[y]===void 0),u.query_reused=_!==void 0,c.cache.mode=g===null?"all-cached":u.reused.length===0?"full":"partial",c.cache.first_run=u.reused.length===0&&!u.query_reused}else{c.cache.mode="uncacheable",c.cache.first_run=!0,u.regenerated=$;const o=await p.full(Y);c.cache.planner_calls+=1,q=o.views.map(_=>({view:_,blockKey:null})),k=o.sql,D=o.lint}}catch(o){const _=Qe(o,"PlannerFailure");return u.status="failed",u.failed={error_type:_.error_type},c.ok=!1,c.diagnostics.push(X(_.diagnostic,"the planner failed")),c}if(u.status="ok",u.views=q.map(({view:o})=>({label:o.label,resource:o.resource,create_sql:o.create_sql})),u.sql=k,u.lint=D.map(e.lintToDiagnostic),c.diagnostics.push(...u.lint),z=q.map(({view:o})=>o.label),c.sql=[...q.map(({view:o})=>o.create_sql),k].join(`;

`),t==="generate")return c;const S=e.engine;if(!S)throw new Error(`stop_after "${t}" needs an engine`);try{await((W=e.stage)==null?void 0:W.call(e))}catch(o){return d.status="failed",d.failed={label:null,resource:null,error_type:"StagingError"},c.ok=!1,c.diagnostics.push({code:"evaluation_error",severity:"error",message:N(o)}),c}const le=new Set(z),G=new Set;for(const[o,_]of a.engineEntries())if(!(_.compositionId!==n||le.has(o)||G.has(o))){G.add(o);try{await S.exec(_.dropSql),a.engineDelete(o),d.dropped.push(o)}catch(b){c.diagnostics.push({code:"compose_retired_view",severity:"warning",message:`Could not drop the retired view "${o}" (${N(b)}); it will be retried on the next run.`})}}d.status="ok";for(const{view:o,blockKey:_}of q){const b=a.engineGet(o.label,_);if(b&&_!==null&&b.createSql===o.create_sql)try{d.created.push({label:o.label,columns:await S.probeColumns(o.columns_sql)}),d.reused.includes(o.label)||d.reused.push(o.label);continue}catch{}try{await S.exec(o.create_sql);const g=await S.probeColumns(o.columns_sql);a.engineSet(o.label,{blockKey:_,compositionId:n,dropSql:o.drop_sql,createSql:o.create_sql}),d.created.push({label:o.label,columns:g}),d.created_labels.push(o.label),d.create_statements+=1}catch(g){const j=await p.wrapCreateFailure(o.label,o.resource,N(g));return d.status="failed",d.failed={label:o.label,resource:o.resource,error_type:j.error_type},c.ok=!1,c.diagnostics.push(X(j.diagnostic,"the view could not be created")),c}}if(t==="create")return c;try{const o=await S.query(k);L.status="ok",L.columns=o.columns,L.row_count=o.rows.length,c.columns=o.columns,c.rows=o.rows}catch(o){L.status="failed",c.ok=!1,c.diagnostics.push({code:"evaluation_error",severity:"error",message:N(o)})}return c}const ee="https://cdn.jsdelivr.net/pyodide/v0.27.7/full/";let f=null,U=!1,Q="";const Be=new Pe,A=[];function Fe(){U=!0;for(const e of A)e();A.length=0}async function x(){U||await new Promise(e=>A.push(e))}self.onmessage=async e=>{const t=e.data;try{const n=await Ke(t);self.postMessage(n)}catch(n){self.postMessage({id:t.id,type:t.type,ok:!1,error:n instanceof Error?n.message:String(n)})}};async function Ke(e){var r;if(e.type==="boot")return He();if(await x(),e.type==="compose_sqlquery"){const s=await te(e.compose,e.resources,e.stop_after,e.composition_id);return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify(s)}}if(he(e.view_definition)){const s=await te(e.view_definition,e.resources,"execute","adhoc");return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify(s)}}if(((r=e.view_definition)==null?void 0:r.resourceType)==="Library"){const s=await ze(e.view_definition,e.setup_sql??[]);if(!s.ok)return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify({schema:1,ok:!1,diagnostics:s.diagnostics})};const a=!(s.setup_sql&&s.setup_sql.length)&&/\bomop\./i.test(s.sql??"")?await C(s.sql,e.resources,[],Ge):await C(s.sql,e.resources,s.setup_sql);return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify(a)}}const t=await We(e.view_definition);if(!t.ok)return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify({schema:1,ok:!1,diagnostics:t.diagnostics})};const n=await C(t.sql,e.resources,t.setup_sql);return{id:e.id,type:e.type,ok:!0,envelope:JSON.stringify(n)}}const ie=(e,t)=>{for(const[n,r]of Object.entries(t))f.globals.set(n,r);return f.runPython(e)},Ue={async exec(e){await h(e)},async probeColumns(e){return(await h(e)).schema.fields.map(n=>n.name)},query:e=>F(e)};function Ye(e,t){return{schema:1,ok:!1,stop_after:t,steps:{generate:{status:"failed",views:[],sql:null,lint:[],reused:[],regenerated:[],query_reused:!1,failed:{error_type:"ComposeDocumentInvalid"}},create:{status:"not_run",created:[],reused:[],created_labels:[],dropped:[],create_statements:0,failed:null},execute:{status:"not_run"}},cache:{first_run:!0,mode:"uncacheable",planner_calls:0,wheel:ae(),engine_generation:V()},diagnostics:[{code:"compose_invalid",severity:"error",message:e}]}}function ae(){return`7f48633ee072‖${Q}`}async function te(e,t,n,r){await x();const s=be(e);if(s)return Ye(s,n);const i=qe(e),a=ke(e),p={};for(const l of e.views)p[l.resource]=ue;return Ve({stop_after:n,composition_id:r,library:i,deps:a,tables:p,cache:Be,wheelTag:ae(),engine_generation:V(),planner:Je(ie),engine:Ue,stage:async()=>{for(const l of K(t))await h(l)},lintToDiagnostic:l=>({code:"unsupported_feature",severity:"warning",message:`${l.message} (line ${l.line}: ${l.excerpt})`,location:{start_line:l.line,end_line:l.line}})})}async function ze(e,t){await x(),f.globals.set("__lib_json",JSON.stringify(e)),f.globals.set("__setup_json",JSON.stringify(t));const n=f.runPython(`
import json
from pathlib import Path
import fhir4ds.viewdef as _v

try:
    from fhir4ds.sqlquery.parser import parse_library
    lib = parse_library(json.loads(__lib_json))
    # Content selection is the planner's (desktop prefers
    # application/sql;dialect=duckdb) — never the adapter's (INV-1).
    from fhir4ds.sqlquery import select_best_content

    sql = select_best_content(lib.content).data

    # Setup DDL ships WITH the sample (setup.sql, generated at build time
    # via the composition runner) — no Pyodide-side composition at runtime
    # (the in-Pyodide duckdb execution proved too heavy and crashed the
    # worker). The App passes it through __setup_json.
    setup_sql = json.loads(__setup_json)
    result = {"ok": True, "sql": sql, "setup_sql": setup_sql}
except Exception as exc:
    from fhir4ds.operations.errors import diagnostic_from_exception
    diag = diagnostic_from_exception(exc, context="sqlquery_library")
    result = {"ok": False, "diagnostics": [diag.to_dict()]}
json.dumps(result)
`);return JSON.parse(n)}async function Ge(){await x();const e=f.runPython(`
import json
from pathlib import Path
import fhir4ds.viewdef as _vd_pkg
from fhir4ds.viewdef.runner import build_composition_plan, render_view_sqls

_manifest = str(Path(_vd_pkg.__file__).parent / "resources" / "omop" / "manifest.json")
_plan = build_composition_plan(_manifest)
_views = render_view_sqls(_plan, Path(_manifest).parent, "__vd_src")
json.dumps({"plan": _plan, "views": _views})
`),{plan:t,views:n}=JSON.parse(e);await h(`CREATE SCHEMA IF NOT EXISTS "${t.schema}"`);const r={},s={};for(const a of n){await h(`CREATE OR REPLACE VIEW ${a.table_sql} AS
${a.sql}`);const p=await h(`SELECT * FROM ${a.table_sql} LIMIT 0`);r[a.name]=p.schema.fields.map(l=>l.name),s[a.name]=a.sql}f.globals.set("__plan_json",JSON.stringify(t)),f.globals.set("__columns_json",JSON.stringify(r)),f.globals.set("__sqls_json",JSON.stringify(s));const i=f.runPython(`
import json
from fhir4ds.viewdef.runner import render_composition_ddl
json.dumps(render_composition_ddl(
    json.loads(__plan_json),
    json.loads(__columns_json),
    sql_by_view=json.loads(__sqls_json),
))
`);return JSON.parse(i)}async function We(e){await x(),f.globals.set("__vd_json",JSON.stringify(e));const t=f.runPython(`
import json
from fhir4ds.viewdef.parser import parse_view_definition
from fhir4ds.viewdef.generator import SQLGenerator

try:
    vd = parse_view_definition(json.loads(__vd_json))
    gen = SQLGenerator(source_table="__vd_src")
    sql = gen.generate(vd)
    # View-target joins (rev 2): inline each referenced library view as a
    # CTE (the spec allows materialize-or-inline). The conceptmap library
    # VD flattens monolithic ConceptMap resources staged in __vd_src.
    setup_sql = []
    view_targets = sorted({j.view for j in vd.joins if j.view})
    if view_targets:
        from pathlib import Path
        import fhir4ds.viewdef as _v
        omop_dir = Path(_v.__file__).parent / "resources" / "omop"
        schema = gen.view_schema or "omop"
        ctes = ['CREATE SCHEMA IF NOT EXISTS "' + schema + '"']
        for vt in view_targets:
            stem = next((s for s in json.load(open(omop_dir / "manifest.json"))["views"]
                         if s.replace("-view", "").replace("-", "_") == vt
                         or s == vt or s.replace(".json", "") == vt), None)
            if stem is None:
                # try by VD name match against each library VD
                for f in omop_dir.glob("*-view.json"):
                    cand = json.load(open(f))
                    if cand.get("name") == vt:
                        stem = f.name.replace(".json", "")
                        break
            if stem is not None:
                tvd = parse_view_definition(json.load(open(omop_dir / (stem + ".json"))))
                tgen = SQLGenerator(source_table="__vd_src")
                tgen.view_schema = schema
                tsql = tgen.generate(tvd)
                ctes.append('CREATE OR REPLACE VIEW "' + schema + '"."' + vt + '" AS\\n' + tsql)
    result = {"ok": True, "sql": sql, "setup_sql": ctes if view_targets else []}
except Exception as exc:
    from fhir4ds.operations.errors import diagnostic_from_exception
    diag = diagnostic_from_exception(exc, context="flatten_view")
    result = {"ok": False, "diagnostics": [diag.to_dict()]}
json.dumps(result)
`);return JSON.parse(t)}async function He(){if(U)return{id:0,type:"boot",ok:!0};const e=Date.now();try{const{loadPyodide:t}=await import(`${ee}pyodide.mjs`);f=await t({indexURL:ee}),await f.loadPackage(["micropip","duckdb","orjson","pyarrow"]);const n=new URL("./fhir4ds_v2-0.0.28-py3-none-any.whl?v=7f48633ee072",import.meta.url).href;f.globals.set("__wheel_url__",n),await f.runPythonAsync(`
import micropip, json

await micropip.install([
    "antlr4-python3-runtime>=4.10",
    "python-dateutil>=2.8",
])
await micropip.install(__wheel_url__, deps=False)
`),f.runPython(`
from fhir4ds.viewdef.parser import parse_view_definition
from fhir4ds.viewdef.generator import SQLGenerator
_vd = parse_view_definition({"resource": "Patient", "select": [{"column": [{"name": "id", "path": "id"}]}]})
_sql = SQLGenerator(source_table="__vd_src").generate(_vd)
assert "id" in _sql, "viewdef boot smoke failed"

import fhir4ds
__wheel_version__ = fhir4ds.__version__
`),Q=f.runPython("__wheel_version__");const r=Me(ie),{initDuckDB:s}=await Promise.resolve().then(function(){return Le});return await s(),Fe(),{id:0,type:"boot",ok:!0,wheelVersion:Q,bootMs:Date.now()-e,capabilities:{compose:r}}}catch(t){for(const n of A)n();return A.length=0,{id:0,type:"boot",ok:!1,error:t instanceof Error?t.message:String(t)}}}
