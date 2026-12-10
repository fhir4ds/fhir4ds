import json
import numbers
from ..engine import util as util
from ..engine.nodes import TypeInfo, FP_Quantity
from ..engine.evaluators import evaluators
from ..engine.invocations import (
    invocation_registry as base_invocation_registry,
)
from .errors import FHIRPathError, FHIRPathEvaluationError


def check_integer_param(val):
    data = util.get_data(val)
    if isinstance(data, bool) or not isinstance(data, int):
        raise FHIRPathError("Expected integer, got: " + str(data))
    return data


def check_number_param(val):
    data = util.get_data(val)
    # Accept numbers or FP_Quantity objects (quantities can participate in math)
    if not isinstance(data, numbers.Number) and not isinstance(data, FP_Quantity):
        raise FHIRPathError("Expected number or quantity, got: " + str(type(data).__name__))
    return data


def _describe_operand(data) -> str:
    """A readable rendering of an offending operand for a type-check message.

    QA-D02-003: ``json.dumps`` raises ``TypeError`` for values that are not
    JSON-serializable (``FP_Quantity``, temporal nodes, ``ResourceNode``), which
    replaced the intended typed ``FHIRPathError`` with a raw ``TypeError`` —
    the error class then no longer identified the function's contract. Fall back
    to the value's own text so the check always raises its contract error.
    """
    try:
        return json.dumps(data)
    except (TypeError, ValueError):
        return str(data)


def check_boolean_param(val):
    data = util.get_data(val)
    if data is True or data is False:
        return data
    raise FHIRPathError("Expected boolean, got: " + _describe_operand(data))


def check_string_param(val):
    data = util.get_data(val)
    if not isinstance(data, str):
        raise FHIRPathError("Expected string, got: " + _describe_operand(data))
    return data


def do_eval(ctx, parentData, node):
    node_type = node["type"]

    if node_type in evaluators:
        evaluator = evaluators.get(node_type)
        try:
            return evaluator(ctx, parentData, node)
        except RecursionError:
            raise FHIRPathEvaluationError(
                "Expression exceeds maximum nesting depth. "
                "Simplify the expression or increase Python's recursion limit."
            ) from None

    raise FHIRPathError("No " + node_type + " evaluator ")


def doInvoke(ctx, fn_name, data, raw_params):
    user_table = ctx.get("userInvocationTable")
    if user_table:
        invocation_registry = {**base_invocation_registry, **user_table}
    else:
        invocation_registry = base_invocation_registry

    if isinstance(fn_name, list) and len(fn_name) == 1:
        fn_name = fn_name[0]

    if not isinstance(fn_name, str) or fn_name not in invocation_registry:
        raise NotImplementedError("Not implemented: " + str(fn_name))

    invocation = invocation_registry[fn_name]

    if "nullable_input" in invocation and util.is_nullable(data):
        return []

    if "arity" not in invocation:
        if raw_params is None or util.is_empty(raw_params):
            res = invocation["fn"](ctx, util.arraify(data))
            return util.arraify(res)

        raise FHIRPathError(fn_name + " expects no params")

    paramsNumber = 0
    if isinstance(raw_params, list):
        paramsNumber = len(raw_params)

    if paramsNumber not in invocation["arity"]:
        raise FHIRPathError(fn_name + " wrong arity: got " + str(paramsNumber))

    params = []
    argTypes = invocation["arity"][paramsNumber]

    thisValue = ctx["$this"] if "$this" in ctx else ctx["dataRoot"]
    for i in range(0, paramsNumber):
        tp = argTypes[i]
        pr = raw_params[i]
        params.append(make_param(ctx, thisValue, tp, pr))

    params.insert(0, data)
    params.insert(0, ctx)

    if "nullable" in invocation:
        if any(util.is_nullable(x) for x in params):
            return []

    res = invocation["fn"](*params)

    return util.arraify(res)


def type_specifier(ctx, parent_data, node):
    identifiers = node["text"].replace("`", "").split(".")
    namespace = None
    name = None

    if len(identifiers) == 2:
        namespace, name = identifiers
    elif len(identifiers) == 1:
        (name,) = identifiers
    else:
        raise FHIRPathError(f"Expected TypeSpecifier node, got {node}")

    explicit_namespace = namespace is not None

    # Validate that the type resolves in the requested model namespace.
    # This catches typos like "string1" and invalid qualified FHIR aliases such
    # as FHIR.Integer while preserving official R4 behavior where
    # System.Patient resolves but does not match a FHIR Patient.
    if namespace == TypeInfo.System:
        if name not in TypeInfo.SYSTEM_TO_FHIR_TYPE and name not in TypeInfo.get_valid_types():
            raise ValueError(f"Unknown type: {node['text']}")
    elif namespace == TypeInfo.FHIR:
        fhir_equivalent = TypeInfo.SYSTEM_TO_FHIR_TYPE.get(name)
        if fhir_equivalent is not None and fhir_equivalent != name:
            raise ValueError(f"Unknown type: {node['text']}")
        if name not in TypeInfo.VALID_FHIR_TYPES:
            raise ValueError(f"Unknown type: {node['text']}")
    elif namespace is not None:
        raise ValueError(f"Unknown type namespace: {namespace}")
    elif name not in TypeInfo.get_valid_types():
        raise ValueError(f"Unknown type: {name}")

    # Infer namespace from casing when unqualified:
    # Capitalized names matching System type map with a DIFFERENT FHIR equivalent
    # → System namespace (e.g., Boolean → System.Boolean since FHIR uses "boolean")
    # Types with the SAME name in both namespaces (e.g., Quantity) stay unqualified
    if namespace is None and name in TypeInfo.SYSTEM_TO_FHIR_TYPE:
        fhir_name = TypeInfo.SYSTEM_TO_FHIR_TYPE[name]
        if fhir_name != name:
            namespace = TypeInfo.System
    elif namespace is None and name and name[0].islower():
        namespace = TypeInfo.FHIR

    type_info = TypeInfo(name=name, namespace=namespace)
    # Preserve whether a System/FHIR namespace was authored. Unqualified
    # capitalized choice specifiers such as Integer can match valueInteger,
    # but explicit System.Integer must stay distinct from FHIR primitives.
    type_info.explicit_namespace = explicit_namespace
    return type_info


param_check_table = {
    "Integer": check_integer_param,
    "Number": check_number_param,
    "Boolean": check_boolean_param,
    "String": check_string_param,
}


def make_param(ctx, parentData, node_type, param):
    if node_type == "Expr":

        def func(data):
            missing = object()
            old_this = ctx.get("$this", missing)
            ctx["$this"] = util.arraify(data)
            try:
                return do_eval(ctx, ctx["$this"], param)
            finally:
                if old_this is missing:
                    ctx.pop("$this", None)
                else:
                    ctx["$this"] = old_this

        return func

    if node_type == "AnyAtRoot":
        ctx["$this"] = ctx["$this"] if "$this" in ctx else ctx["dataRoot"]
        return do_eval(ctx, ctx["$this"], param)

    if node_type == "Identifier":
        if param["type"] == "TermExpression":
            return param["text"]

        raise FHIRPathError("Expected identifier node, got " + json.dumps(param))

    if node_type == "TypeSpecifier":
        return type_specifier(ctx, parentData, param)

    ctx["$this"] = parentData
    res = do_eval(ctx, parentData, param)

    if node_type == "Any":
        return res

    if isinstance(node_type, list):
        if len(res) == 0:
            return []
        else:
            node_type = node_type[0]
            # After unwrapping, check if it's Any
            if node_type == "Any":
                return res

    if len(res) > 1:
        raise FHIRPathError(
            "Unexpected collection"
            + json.dumps(res)
            + "; expected singleton of type "
            + node_type
        )

    if len(res) == 0:
        return []

    if node_type not in param_check_table:
        raise FHIRPathError("Implement me for " + node_type)

    check = param_check_table[node_type]

    return check(res[0])


def infix_invoke(ctx, fn_name, data, raw_params):
    invocation_registry = {
        **base_invocation_registry,
        **(ctx.get("userInvocationTable") or {}),
    }
    if fn_name not in invocation_registry or "fn" not in invocation_registry[fn_name]:
        raise NotImplementedError("Not implemented " + fn_name)

    invocation = invocation_registry[fn_name]
    paramsNumber = len(raw_params)

    if paramsNumber != 2:
        raise NotImplementedError("Infix invoke should have arity 2")

    argTypes = invocation["arity"][paramsNumber]

    if argTypes is not None:
        params = [ctx]

        # Evolution iter 6 QA-007 (2026-09-20): §4.4.1 empty propagation
        # takes precedence over operand type/singleton errors for nullable
        # operators. make_param raises 'Unexpected collection' for multi-item
        # Number/String/... operands BEFORE the nullable check below could
        # see an EMPTY sibling param, so `('a'|'b') / {}` aborted the whole
        # expression while native returned empty. For nullable invocations,
        # evaluate all params deferring captured errors; if any param
        # GENUINELY evaluated to empty, empty wins (return []). If a param
        # errored with no empty sibling, re-raise (`1 / 'a'` inside a union
        # operand must still abort the enclosing expression — FP-19
        # EXPLORER doctrine). Non-nullable invocations keep the original
        # eager behavior (e.g. `{} ~ {}` is true; empties must reach fn).
        if "nullable" in invocation:
            _PARAM_ERROR = object()
            deferred_error = None
            for i in range(0, paramsNumber):
                argType = argTypes[i]
                rawParam = raw_params[i]
                try:
                    params.append(make_param(ctx, data, argType, rawParam))
                except (FHIRPathError, ValueError) as exc:
                    if deferred_error is None:
                        deferred_error = exc
                    params.append(_PARAM_ERROR)

            if any(util.is_nullable(x) for x in params):
                return []
            if deferred_error is not None:
                raise deferred_error
        else:
            for i in range(0, paramsNumber):
                argType = argTypes[i]
                rawParam = raw_params[i]
                params.append(make_param(ctx, data, argType, rawParam))

        res = invocation["fn"](*params)
        return util.arraify(res)

    raise ValueError(fn_name + " wrong arity: got " + str(paramsNumber))
