"""Closed, call-bound native decisions and owned source bytes; no plan synthesis."""

import copy, hashlib, json, re
from pathlib import Path

VERSION = "model-authored-stdout-v1"
MAX_OUTPUT_BYTES = 90000
FEEDBACK_POLICY = "schema-feedback-v1"


class OutputFeedback(ValueError):
    """Only output shape/format feedback; authority and identity stay fatal."""

    def __init__(self, message, category, field_path):
        super().__init__(message)
        self.category = category
        self.field_path = field_path


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def provider_root(schema):
    """Observed native tool transport requires a plain closed object root."""
    if schema.get("type") != "object" or schema.get("additionalProperties") is not False:
        raise PermissionError("Provider output schema requires the existing closed object root")
    if any(key in schema for key in ("oneOf", "allOf", "anyOf")):
        raise PermissionError("Native provider rejects top-level schema combinators")
    return schema


def validate(value, schema, path="output"):
    def fail(reason):
        raise OutputFeedback(path + " " + reason, "schema", path)

    if "const" in schema and (type(value) is not type(schema["const"]) or value != schema["const"]):
        fail("const mismatch")
    if "enum" in schema and not any(type(value) is type(x) and value == x for x in schema["enum"]):
        fail("enum mismatch")
    kind = schema.get("type")
    kinds = kind if isinstance(kind, list) else [kind] if kind else []
    checks = {
        "object": lambda: isinstance(value, dict),
        "array": lambda: isinstance(value, list),
        "string": lambda: isinstance(value, str),
        "integer": lambda: type(value) is int,
        "boolean": lambda: type(value) is bool,
        "null": lambda: value is None,
        "number": lambda: type(value) in (int, float),
    }
    if kinds and not any(checks[k]() for k in kinds):
        fail("type mismatch")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        if not set(schema.get("required", [])) <= set(value):
            fail("required fields missing")
        if schema.get("additionalProperties") is False and set(value) - set(props):
            fail("unknown fields")
        for name, sub in props.items():
            if name in value:
                validate(value[name], sub, path + "." + name)
    if isinstance(value, list):
        if not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", 100000):
            fail("array length")
        for index, item in enumerate(value):
            validate(item, schema.get("items", {}), path + "[" + str(index) + "]")
    if isinstance(value, str):
        if not schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", 131072):
            fail("string length")
        if "pattern" in schema and not re.fullmatch(schema["pattern"], value):
            fail("pattern mismatch")
    if type(value) in (int, float) and value < schema.get("minimum", value):
        fail("below minimum")
    for name in ("oneOf", "anyOf"):
        if name in schema:
            count = 0
            for branch in schema[name]:
                try:
                    validate(value, branch, path)
                    count += 1
                except ValueError:
                    pass
            if count == 0 or name == "oneOf" and count != 1:
                fail(name + " mismatch")


def safe_path(root, name):
    root = Path(root).absolute()
    if (
        not isinstance(name, str)
        or not name
        or Path(name).is_absolute()
        or ".." in Path(name).parts
        or "\\" in name
    ):
        raise PermissionError("Relative owned path required")
    p = root / name
    if any(x.is_symlink() for x in [p, *p.parents]) or not p.is_relative_to(root):
        raise PermissionError("Symlink/traversal output path rejected")
    if p.exists() and (not p.is_file() or p.stat().st_nlink != 1):
        raise PermissionError("Output must be a singly linked regular file")
    return p


def contract(order, attempt, result_schema):
    schema = copy.deepcopy(result_schema)
    schema["properties"]["attempt_id"] = {"type": "string", "const": attempt}
    schema["properties"]["tests"]["maxItems"] = 0
    protocol = order.get("host_protocol")
    owned = {}
    if protocol:
        native = copy.deepcopy(protocol["output_schema"])
        native["properties"]["attempt_id"] = {"type": "string", "const": attempt}
        schema["properties"]["decision"] = {"anyOf": [native, {"type": "null"}]}
        schema["required"].append("decision")
        # Cross-field status/decision/artifacts coupling stays in validate_bound.
        # Native tool input_schema rejects combinators at the root (cp24 API400).
        kind = "decision"
        origin = digest(protocol["output_schema"])
    else:
        names = order["execution"]["hierarchy"]["owned_files"]
        if not names or len(names) != len(set(names)):
            raise PermissionError("Nonempty unique member ownership required")
        for name in names:
            p = safe_path(order["cwd"], name)
            owned[name] = {
                "path": str(p),
                "before_sha256": hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None,
            }
        schema["properties"]["source_contents"] = {
            "type": "array",
            "maxItems": len(names),
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "path": {"type": "string", "enum": names},
                    "before_sha256": {"type": ["string", "null"]},
                    "content": {"type": "string", "maxLength": 64000},
                },
                "required": ["path", "before_sha256", "content"],
            },
        }
        schema["required"].append("source_contents")
        kind = "sources"
        origin = None
    phase = order.get("_trusted_readback_phase")
    if phase:
        if kind != "sources" or phase not in {"implementation", "verification"}:
            raise PermissionError("Readback phases require exact member ownership")
        if phase == "implementation":
            schema["properties"]["status"]["enum"] = ["awaiting_verification", "blocked", "failed"]
        else:
            if __package__:
                from .post_apply_readback import validate_version_context
            else:
                from post_apply_readback import validate_version_context
            versions = validate_version_context(order)
            if set(versions) != set(owned) or any(
                owned[n]["before_sha256"] != v["after_sha256"] for n, v in versions.items()
            ):
                raise PermissionError("Verification versions differ from current owned files")
            kind = "readback"
            schema["properties"].pop("source_contents")
            schema["required"].remove("source_contents")
            schema["properties"]["readback_observations"] = {
                "type": "array",
                "maxItems": len(owned),
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "path": {"type": "string", "enum": list(owned)},
                        "sha256": {"type": "string", "minLength": 64, "maxLength": 64},
                        "matches_contract": {"type": "boolean"},
                        "observation": {"type": "string", "minLength": 1, "maxLength": 4000},
                    },
                    "required": ["path", "sha256", "matches_contract", "observation"],
                },
            }
            schema["required"].append("readback_observations")
    provider_root(schema)
    return {
        "version": VERSION,
        "feedback_policy": FEEDBACK_POLICY,
        "validator_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "kind": kind,
        "readback_phase": phase,
        "attempt_id": attempt,
        "schema": schema,
        "schema_sha256": digest(schema),
        "native_output_schema_sha256": origin,
        "owned_files": owned,
        "max_bytes": MAX_OUTPUT_BYTES,
        "readback_versions": copy.deepcopy(order.get("_trusted_post_apply_versions"))
        if phase == "verification"
        else None,
    }


def validate_bound(payload, binding):
    c = binding["output_contract"]
    if (
        c["version"] != VERSION
        or digest(c["schema"]) != c["schema_sha256"]
        or c["attempt_id"] != binding["attempt_id"]
    ):
        raise PermissionError("Output contract binding mismatch")
    # Legacy archived contracts remain verifiable but cannot receive feedback exemptions.
    if "feedback_policy" in c and (
        c["feedback_policy"] != FEEDBACK_POLICY
        or c.get("validator_sha256") != hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    ):
        raise PermissionError("Output validator source differs from call binding")
    if not isinstance(payload, dict):
        raise OutputFeedback("Output must be an object", "schema", "output")
    if "attempt_id" in payload and payload["attempt_id"] != binding["attempt_id"]:
        raise PermissionError("Output attempt identity mismatch")
    decision = payload.get("decision")
    if (
        isinstance(decision, dict)
        and "attempt_id" in decision
        and decision["attempt_id"] != binding["attempt_id"]
    ):
        raise PermissionError("Decision attempt identity mismatch")
    if c["kind"] == "sources" and isinstance(payload.get("source_contents"), list):
        for item in payload["source_contents"]:
            if not isinstance(item, dict):
                continue
            if "path" in item:
                name = item["path"]
                if not isinstance(name, str) or name not in c["owned_files"]:
                    raise PermissionError("Source output outside exact ownership")
                if (
                    "before_sha256" in item
                    and item["before_sha256"] != c["owned_files"][name]["before_sha256"]
                ):
                    raise PermissionError("Model source base hash differs from bound version")
    if len(canonical(payload)) > c["max_bytes"]:
        raise OutputFeedback(
            "Structured output exceeds bounded byte limit", "output_size", "output"
        )
    if payload.get("status") == "success" and c["kind"] == "decision":
        if decision is None:
            raise OutputFeedback(
                "Success requires a non-null decision", "decision_required", "output.decision"
            )
        if payload.get("artifacts") != ["decision.json"]:
            raise OutputFeedback(
                "Successful decision must name exactly decision.json",
                "decision_artifacts",
                "output.artifacts",
            )
    validate(payload, c["schema"])
    applicable = (
        payload["status"] == "success"
        or payload["status"] == "awaiting_verification"
        and c.get("readback_phase") == "implementation"
    )
    if not applicable:
        if (
            payload["artifacts"]
            or (payload.get("decision") is not None)
            or payload.get("source_contents")
        ):
            raise OutputFeedback(
                "Non-success must carry no applicable output", "non_success_output", "output"
            )
    elif c["kind"] == "sources":
        sources = payload["source_contents"]
        names = [x["path"] for x in sources]
        if len(names) != len(set(names)) or payload["artifacts"] != names:
            raise OutputFeedback(
                "Unique source paths must equal returned artifacts in order",
                "source_artifacts",
                "output.artifacts",
            )
        if c.get("readback_phase") == "implementation" and set(names) != set(c["owned_files"]):
            raise OutputFeedback(
                "Implementation must return every exact owned path",
                "source_artifacts",
                "output.artifacts",
            )
    elif c["kind"] == "readback":
        rows = payload["readback_observations"]
        names = [r["path"] for r in rows]
        if (
            len(names) != len(set(names))
            or set(names) != set(c["owned_files"])
            or payload["artifacts"] != names
        ):
            raise OutputFeedback(
                "Readback success must cover each bound artifact once",
                "readback_coverage",
                "output.readback_observations",
            )
        for row in rows:
            if row["sha256"] != c["owned_files"][row["path"]]["before_sha256"]:
                raise PermissionError("Model readback version differs from post-apply binding")
            if row["matches_contract"] is not True:
                raise OutputFeedback(
                    "Unmatched readback cannot claim success",
                    "readback_comparison",
                    "output.readback_observations",
                )
    return payload


def feedback_evidence(payload, binding, error):
    """Bounded structural projection. Never copy notes, summaries, source or args."""
    c = binding["output_contract"]
    allowed = set(c["owned_files"]) if c["kind"] in {"sources", "readback"} else {"decision.json"}
    projection = {"is_object": isinstance(payload, dict)}
    if isinstance(payload, dict):
        allowed_statuses = ["success", "blocked", "failed"] + (
            ["awaiting_verification"] if c.get("readback_phase") == "implementation" else []
        )
        projection.update(
            status=payload.get("status")
            if payload.get("status") in allowed_statuses
            else "<invalid>",
            attempt_matches=payload.get("attempt_id") == binding["attempt_id"],
        )
        artifacts = payload.get("artifacts")
        projection["artifacts"] = (
            [x if isinstance(x, str) and x in allowed else "<unapproved>" for x in artifacts[:8]]
            if isinstance(artifacts, list)
            else "<not-array>"
        )
        projection["artifacts_count"] = len(artifacts) if isinstance(artifacts, list) else None
        decision = payload.get("decision")
        projection["decision_non_null"] = decision is not None
        if isinstance(decision, dict):
            projection["decision_attempt_matches"] = (
                decision.get("attempt_id") == binding["attempt_id"]
            )
    evidence = {
        "policy": FEEDBACK_POLICY,
        "category": error.category,
        "field_paths": [error.field_path[:256]],
        "payload_sha256": digest(payload),
        "payload_utf8_bytes": len(canonical(payload)),
        "permitted_payload_projection": projection,
        "omitted": "all free text, arguments, source contents and unapproved field values",
    }
    if len(canonical(evidence)) > 8192:
        raise PermissionError("Feedback evidence exceeds bounded size")
    return evidence


def model_order(order, c):
    value = copy.deepcopy(order)
    if c["kind"] == "decision":
        replacement = 'Return exactly one model-authored public action in structured_output.decision with the exact attempt_id. For status success, decision must be non-null and artifacts must be exactly ["decision.json"], naming the file the host will create. For blocked or failed, decision must be null and artifacts empty. Do not write decision.json; after validation the host serializes your object unchanged.'
        rules = value["host_protocol"]["rules"]
        if not any("public action in decision.json" in r for r in rules):
            raise PermissionError("Native decision output rule missing")
        value["host_protocol"]["rules"] = [
            replacement if "public action in decision.json" in r else r for r in rules
        ]
        task = value.get("task")
        if not isinstance(task, dict):
            raise PermissionError("Native planning order must have nested task instructions")
        sentence = "author one plan/judgment action in decision.json."
        if sentence not in task.get("description", ""):
            raise PermissionError("Native decision description sentence missing")
        task["description"] = task["description"].replace(
            sentence,
            "author one plan/judgment action in structured_output.decision. " + replacement,
            1,
        )
        task["constraints"] = [
            replacement if "public action in decision.json" in r else r
            for r in task.get("constraints", [])
        ]
    value["output_transport"] = {
        "version": VERSION,
        "kind": c["kind"],
        "owned_files": c["owned_files"],
        "instruction": "Use the call-bound StructuredOutput for one successful final output. If it reports recoverable schema/format feedback, correct that output within this same session and existing deadline. Access, identity, evidence and unclassified tool failures remain fatal. Proven readonly directory EISDIR is recorded under read_usage_guidance and never counts as a successful Read. Write/Edit are unavailable. Provide exact UTF-8 source content and bound before_sha256 for member artifacts; read each existing source version first. The host preserves prior bytes and applies only your returned bytes after stop/evidence validation. tests must be empty: checks before application do not certify returned new bytes. Independent lead/CTO fixed checks inspect applied files. Public fixed-check PASS verifies candidate-process-reported return values only; T06 input immutability is not verified. The frozen old[title] assertion does not observe candidate-side mutation.",
    }
    if c.get("readback_phase") == "implementation":
        value["output_transport"]["instruction"] = (
            "This is only the implementation phase of the same native task. Read the existing owned files and propose exact UTF-8 source_contents with bound before_sha256. Write/Edit remain unavailable. Return status awaiting_verification, never success. The host applies your exact bytes only after this process stops. Your actual task/constraints are unchanged: do not claim read-back or task completion in this phase. A distinct small-worker invocation then Reads the actual applied version and must verify the original contract before it can report success. tests=[]; a test of the old version cannot certify the proposed bytes."
        )
    elif c["kind"] == "readback":
        value["verification_phase_priority"] = {
            "mode": "verify_applied_owned_version_only",
            "precedence": "This phase instruction overrides implementation and test-return wording in the original task; the original task remains the unchanged acceptance contract.",
            "instruction": "Read every required current owned/upstream file first. Run the allowed fixed public_test once against the current applied version. On a confirmed attributable owned defect, stop additional exploration and return a short failed or blocked StructuredOutput now. Do not implement or fix code here. For a negative report, artifacts=[] and tests=[]; cover every owned path/current SHA in readback_observations, mark the owned defect matches_contract=false, and explain original requirement versus observed error. Put actual failed test names, exit code, cause and unverified scope in summary/risks. Other-team report failures alone do not establish your owned defect. Use the explicitly configured shared remaining work deadline and phase timeout, no reset/retry. Permission, integrity, missing evidence, provider/timeout and unproven stop remain fatal. This does not guarantee a response before the configured deadline.",
        }
        value["output_transport"]["instruction"] = (
            "Follow verification_phase_priority first. This is a distinct post-apply verification invocation for the original native task. Implementation has stopped and the exact model-authored bytes were applied. Read every current owned artifact yourself, compare actual bytes to every original task requirement, and report path, bound current SHA-256 version, matches_contract and a concrete observation in readback_observations. The host version hash is a binding, not your judgment. No source_contents, Write/Edit or source reapplication. Return success only if your actual Read-back comparisons satisfy the unchanged task; otherwise blocked/failed with honest risks. tests=[]; independent leader checks and acceptance occur later."
        )
        value["output_transport"]["post_apply_versions"] = {
            n: {k: v for k, v in row.items() if k in {"before_sha256", "after_sha256"}}
            for n, row in c["readback_versions"]["files"].items()
        }
        value.pop("_trusted_post_apply_versions", None)
    value["read_usage_guidance"] = {
        "policy": "bound-directory-read-usage-v1",
        "instruction": "Read requires a file path, never a directory. Use Glob with an in-scope relative pattern to discover filenames. Only a proven allowed-directory EISDIR can remain a recorded usage error; it is not a successful Read and grants no access. Read every required owned/upstream/reviewed file successfully before final output. Permission, scope, links, identity, integrity, unknown tool errors, missing evidence, provider/timeout and unproven stop remain fatal. No extra model call or deadline reset.",
    }
    return value
