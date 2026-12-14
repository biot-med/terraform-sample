import glob
import json
import os
import re
import subprocess
import sys

import requests

CURRENT_PATH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(CURRENT_PATH, os.pardir)))

def fetch_biot_templates(base_url, token):
    params = {
        "searchRequest": json.dumps({
            "limit": 10000
        })
    }
    headers = {
        "Authorization": f"Bearer {token}"
    }

    response = requests.get(f"{base_url}/settings/v1/templates/minimized", headers=headers, params=params)
    response.raise_for_status()
    data = response.json()

    return data

RESOURCE_TYPE = "biot_template"
TEMPLATES_MAP_VAR_NAME = "biot_templates_map"
INDENT = "  "

# Keys that should be rendered using jsonencode() when they contain JSON strings
JSON_ENCODE_KEYS = ["value_json", "default_value"]

# Set by the provider, not configurable - skipped when rendering nested attributes
READ_ONLY_KEYS = ["id", "public_access"]

# Set by the provider on built-in attributes only - skipped inside their validation
BUILTIN_READ_ONLY_VALIDATION_KEYS = ["allowed_extensions"]

class RawHCL: #Used for when formating values using terraform functions like 'lookup' to not have unwanted ""
    def __init__(self, expr):
        self.expr = expr

    def __str__(self):
        return self.expr

def prompt_if_missing(value, prompt_message):
    return value or input(f"{prompt_message}: ").strip()

def get_full_template_name(entity_type, template_name):
    return f"module.templates.module.{entity_type}.{RESOURCE_TYPE}.{template_name}"

def get_template_resource_by_id(template_id):
    with open("./terraform.tfstate", 'r') as f:
        state = json.load(f)
    
    all_resources = state.get("resources", [])

    for resource in all_resources:
        if resource.get("type") != RESOURCE_TYPE:
            continue

        for instance in resource.get("instances", []):
            attributes = instance.get("attributes", {})
            if attributes.get("id") == template_id:
                return resource  # return the whole matching resource
    
    return None

def get_template_resource(entity_type, template_name):
    with open("./terraform.tfstate", 'r') as f:
        state = json.load(f)
    
    all_resources = state.get("resources", [])

    for resource in all_resources:
        if resource.get("type") != RESOURCE_TYPE:
            continue

        for instance in resource.get("instances", []):
            attributes = instance.get("attributes", {})
            if attributes.get("name") == template_name and attributes.get("entity_type") == entity_type:
                return resource  # return the whole matching resource
    
    return None

def _hcl_name(text):
    return re.sub(r"[^A-Za-z0-9_]", "_", text)

def reference_variable_name(entity_type, resource_name):
    """The input a module gets for a template of another entity type, e.g. generic_entity__distributor_id"""
    return f"{_hcl_name(entity_type)}__{resource_name}_id"

def _module_entity_type(resource):
    """The entity type of a template's module in the state, e.g. device for module.templates.module.device"""
    module = resource.get("module") or ""
    prefix = "module.templates.module."
    return module[len(prefix):] if module.startswith(prefix) else None

def _template_references(attributes):
    """The ids of the templates a template's attributes point to - its parent and every valid_templates_to_reference"""
    ids = [attributes["parent_template_id"]] if attributes.get("parent_template_id") else []

    def collect(data):
        if isinstance(data, dict):
            for key, value in data.items():
                if key == "valid_templates_to_reference" and isinstance(value, list):
                    ids.extend(v for v in value if isinstance(v, str))
                else:
                    collect(value)
        elif isinstance(data, list):
            for item in data:
                collect(item)

    collect(attributes)
    return ids

def read_cyclic_references():
    """
    The references between templates in the state that are part of a cycle, as (from_id, to_id) - e.g. two templates
    that reference each other, or a template that references itself. Terraform can't order those, so they keep the
    biot_templates_map lookup instead of a resource reference.
    """
    if not os.path.exists("terraform.tfstate"):
        return set()
    with open("terraform.tfstate", "r") as f:
        state = json.load(f)

    graph = {}
    for resource in state.get("resources", []):
        if resource.get("type") != RESOURCE_TYPE or resource.get("mode") != "managed":
            continue
        for instance in resource.get("instances", []):
            attributes = instance.get("attributes", {})
            if attributes.get("id"):
                graph[attributes["id"]] = set(_template_references(attributes))

    def reaches(start, target):
        seen, stack = set(), [start]
        while stack:
            node = stack.pop()
            if node == target:
                return True
            if node not in seen:
                seen.add(node)
                stack.extend(graph.get(node, ()))
        return False

    return {(source, target) for source, targets in graph.items() for target in targets if reaches(target, source)}

def template_reference(template_id, from_template, cyclic_references):
    """
    The HCL for the id of a template another template points to. A managed template is referenced as a resource -
    directly in the same module, through a module input from another one - so Terraform creates it first and a new
    environment needs no ids up front. References in a cycle use the biot_templates_map lookup, and templates that
    aren't managed keep their id.
    """
    template_resource = get_template_resource_by_id(template_id)
    referenced_type = _module_entity_type(template_resource) if template_resource else None
    if referenced_type is None:
        return f'"{template_id}"'

    resource_name = template_resource["name"]
    if (from_template.get("id"), template_id) in cyclic_references:
        template_name = extract_template_value_from_resource(template_resource, "name")
        return f'lookup(var.{TEMPLATES_MAP_VAR_NAME}["{template_name}"], "id", null)'
    if referenced_type == from_template.get("entity_type"):
        return f"{RESOURCE_TYPE}.{resource_name}.id"
    return f"var.{reference_variable_name(referenced_type, resource_name)}"

def convert_valid_templates_to_reference(value, from_template, cyclic_references):
    """Convert a list of template IDs to references to those templates."""
    if not isinstance(value, list) or not value:
        return value

    references = [
        template_reference(template_id, from_template, cyclic_references) if isinstance(template_id, str) else str(template_id)
        for template_id in value
    ]
    return RawHCL("[ " + ", ".join(references) + " ]")

def process_valid_templates_recursively(data, from_template, cyclic_references):
    """Recursively process data structure to convert valid_templates_to_reference values."""
    if isinstance(data, dict):
        processed = {}
        for key, value in data.items():
            if key == "valid_templates_to_reference":
                processed[key] = convert_valid_templates_to_reference(value, from_template, cyclic_references)
            elif isinstance(value, (dict, list)):
                processed[key] = process_valid_templates_recursively(value, from_template, cyclic_references)
            else:
                processed[key] = value
        return processed
    elif isinstance(data, list):
        return [process_valid_templates_recursively(item, from_template, cyclic_references) for item in data]
    else:
        return data

def remove_builtin_read_only_validation(attributes):
    builtin_attributes = attributes.get("builtin_attributes")
    if not builtin_attributes:
        return attributes
    cleaned_builtin_attributes = [
        {**attribute, "validation": {
            key: value for key, value in attribute["validation"].items()
            if key not in BUILTIN_READ_ONLY_VALIDATION_KEYS
        }} if isinstance(attribute.get("validation"), dict) else attribute
        for attribute in builtin_attributes
    ]
    return {**attributes, "builtin_attributes": cleaned_builtin_attributes}

def generate_resource_block(resource, level=0):
    resource_type = resource["type"]
    resource_name = resource["name"]
    attributes = resource.get("attributes", {})
    last_keys_to_render = ["custom_attributes", "builtin_attributes", "template_attributes"]

    # Process attributes recursively to convert valid_templates_to_reference at all nesting levels
    cyclic_references = read_cyclic_references()
    from_template = {"id": attributes.get("id"), "entity_type": attributes.get("entity_type")}
    attributes = process_valid_templates_recursively(attributes, from_template, cyclic_references)
    attributes = remove_builtin_read_only_validation(attributes)

    indent = INDENT * level
    lines = [f'{indent}resource "{resource_type}" "{resource_name}" {{']

    for key, value in attributes.items():
        if key == "id" or key in last_keys_to_render:
            continue  # Skip top-level "id"
        
        if key == "parent_template_id" and value is not None:
            value = RawHCL(template_reference(value, from_template, cyclic_references))

        lines.append(render_block(key, value, level + 1))

    # Handling custom, builtin and template attributes last for readability of the .tf file.
    for key in last_keys_to_render:
        value = attributes.get(key)
        if value is not None:
            lines.append(render_block(key, value, level + 1))

    lines.append(f"{indent}}}")
    return "\n".join(lines)

def render_block(name, content, level):
    indent = INDENT * level

    # Special case for template_attributes list
    if name == "template_attributes" and isinstance(content, list):
        lines = [f"{indent}{name} = ["]
        for item in content:
            lines.append(f"{indent}{INDENT}{{")
            for k, v in item.items():
                if k in READ_ONLY_KEYS:
                    continue  # skip read-only fields inside template_attributes
                if should_use_jsonencode(k, v):
                    # Render value with jsonencode if key is in JSON_ENCODE_KEYS
                    rendered_value = render_value_json(v, level + 2)
                    lines.append(f"{indent}{INDENT*2}{k} = {rendered_value}")
                else:
                    # normal rendering for other fields
                    rendered_val = format_value(v, level + 2)
                    lines.append(f"{indent}{INDENT*2}{k} = {rendered_val}")
            lines.append(f"{indent}{INDENT}}},")
        lines.append(f"{indent}]")
        return "\n".join(lines)

    # default rendering
    return f"{indent}{name} = {format_value(content, level)}"

def should_use_jsonencode(key, value):
    """
    Determine if a key-value pair should use jsonencode().
    Returns True if the key is in JSON_ENCODE_KEYS and the value is a JSON string
    that parses to an object or array.
    """
    if key not in JSON_ENCODE_KEYS:
        return False
    
    if not isinstance(value, str) or value is None:
        return False
    
    try:
        parsed = json.loads(value)
        # Only use jsonencode for objects and arrays, not primitives
        return isinstance(parsed, (dict, list))
    except (json.JSONDecodeError, ValueError):
        return False

def render_value_json(value, indent_level):
    indent = INDENT * indent_level
    try:
        # If value is a JSON string, parse it to pretty JSON for jsonencode
        parsed = json.loads(value) if isinstance(value, str) else value
        pretty_json = json.dumps(parsed, indent=2)
        # Format with indentation
        json_lines = pretty_json.splitlines()
        formatted_json = "\n".join(indent + "  " + line for line in json_lines)
        return f"jsonencode(\n{formatted_json}\n{indent})"
    except Exception:
        # Fallback: just render as a quoted string (escape backslashes and quotes)
        escaped = str(value).replace('\\', '\\\\').replace('"', '\\"')
        return f"\"{escaped}\""

def format_value(value, level=1):
    indent = INDENT * level
    next_indent = INDENT * (level + 1)

    if isinstance(value, RawHCL):
        return str(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    elif isinstance(value, str):
        if '\n' in value:
            heredoc_tag = "EOT"
            return f"<<-{heredoc_tag}\n{value.strip()}\n{heredoc_tag}"
        else:
            # Escape backslashes first, then double quotes
            escaped = value.replace('\\', '\\\\').replace('"', '\\"')
            return f"\"{escaped}\""
    elif value is None:
        return "null"
    elif isinstance(value, (int, float)):
        return str(value)
    elif isinstance(value, list):
        if all(isinstance(item, (str, int, float, bool)) for item in value):
            return "[ " + ", ".join(format_value(item, level) for item in value) + " ]"
        elif all(isinstance(item, dict) for item in value):
            # Render list of dicts
            lines = ["["]
            for item in value:
                lines.append(f"{next_indent}{{")
                for key, val in item.items():
                    if key in READ_ONLY_KEYS:
                        continue  # Skip read-only fields in nested dict
                    lines.append(f"{next_indent}{INDENT}{key} = {format_value(val, level + 2)}")
                lines.append(f"{next_indent}}},")
            lines.append(f"{indent}]")
            return "\n".join(lines)
        else:
            return "[ " + ", ".join(format_value(item, level) for item in value) + " ]"
    elif isinstance(value, dict):
        lines = ["{"]
        for key, val in value.items():
            if key in READ_ONLY_KEYS:
                continue  # Skip read-only fields in object
            # Check if this key should use jsonencode
            if should_use_jsonencode(key, val):
                rendered_val = render_value_json(val, level + 1)
                lines.append(f"{next_indent}{key} = {rendered_val}")
            else:
                lines.append(f"{next_indent}{key} = {format_value(val, level + 1)}")
        lines.append(f"{indent}}}")
        return "\n".join(lines)

    return f"\"{value}\""

def extract_template_value_from_resource(template_resource, key):
    instances = template_resource.get("instances", [])
    if not instances:
        print("No instances found in template resource.")
        return

    instance = instances[0]
    return instance.get("attributes", {})[key]

def write_tf_file(project_dir, template_resource, entity_type, template_name):
    filepath = os.path.join(f"{project_dir}/modules/templates/{entity_type}", f"{template_name}.tf")

    instances = template_resource.get("instances", [])
    if not instances:
        print("No instances found in template resource.")
        return

    instance = instances[0]
    resource_block = {
        "type": template_resource["type"],
        "name": template_resource["name"],
        "attributes": instance.get("attributes", {})
    }

    os.makedirs(os.path.dirname(filepath), exist_ok=True)
    with open(filepath, "w") as f:
        f.write(generate_resource_block(resource_block).strip() + "\n")

def get_module_name(entity_type):
    return f"{entity_type}_templates"

def add_tf_module_to_main():
    # main_tf_path = os.path.join(CURRENT_PATH, "main.tf")
    module_block = f"""module templates {{
    source = "../../modules/templates"
}}"""

    with open("./main.tf", "a") as f:
        f.write("\n" + module_block)
        print(f"Added module block for [templates] to main.tf")

def create_providers_tf(dir_path):
    from common_utils import read_main_tf_required_providers
    
    providers_tf_path = os.path.join(dir_path, "providers.tf")
    
    # Read required_providers from current working directory's main.tf
    required_providers = read_main_tf_required_providers()
    
    content = f'''terraform {{
{required_providers}
}}
'''.lstrip()

    with open(providers_tf_path, "w") as f:
        f.write(content)

    print(f"Created providers.tf in {dir_path}")

def create_main_tf(project_dir):
    main_tf_path = os.path.join(project_dir, "main.tf")

    with open(main_tf_path, "w") as f:
        f.write("\n")

    print(f"Created empty main.tf for [{project_dir}]")

# Returns true if created, false if not.
def create_module_if_not_exist(dir_path, include_main=True):
    if not os.path.exists(dir_path):
        os.makedirs(f"{dir_path}", exist_ok=True)
        create_providers_tf(dir_path)
        create_template_ids_variable_file(dir_path)
        if include_main:
            create_main_tf(dir_path)
        return True
    
    return False
    
def add_module_to_main(main_dir_path, module_name, module_source):
    module_block = f"""module {module_name} {{
    source = "{module_source}"
"""
    module_block += "    biot_templates_map = var.biot_templates_map\n"

    module_block += "}"

    with open(f"{main_dir_path}/main.tf", "a") as f:
        f.write("\n" + module_block)
        print(f"Added module block for [{module_name}] to [{main_dir_path}/main.tf]")

def remove_module_from_main(main_dir_path, module_name):
    main_tf_path = f"{main_dir_path}/main.tf"

    try:
        with open(main_tf_path, "r") as f:
            content = f.read()

        # Regex pattern to match the entire module block
        pattern = rf'\n?module\s+"?{re.escape(module_name)}"?\s*{{.*?^\}}'  # non-greedy match up to closing }
        updated_content = re.sub(pattern, '', content, flags=re.DOTALL | re.MULTILINE)

        with open(main_tf_path, "w") as f:
            f.write(updated_content)

        print(f"Removed module block for [{module_name}] from [{main_tf_path}]")

    except FileNotFoundError:
        print(f"File not found: {main_tf_path} while trying to rollback template")
    except Exception as e:
        print(f"Error removing module block: {e}")

def run_terraform_init(working_dir="./"):
    """
    Runs `terraform init` in the specified working directory.
    Defaults to the current directory.
    """
    print("Installing modules (terraform init)...")
    result = subprocess.run(["terraform", "init"], cwd=working_dir, capture_output=True, text=True)

    if result.returncode != 0:
        print("Terraform init failed.")
        print("STDOUT:", result.stdout)
        print("STDERR:", result.stderr)
        raise RuntimeError("Terraform initialization failed.")

def generate_output_tf_if_needed(project_dir, entity_type, template_name, template_id):
    if entity_type not in {"patient", "device"}:
        return  # Do nothing
    
    dir_path = os.path.join(project_dir, "modules", "templates", entity_type)

    output_tf_path = os.path.join(dir_path, "output.tf")

    output_block = f'''
output "{template_name}_id" {{
  value = "{template_id}"
}}
'''.lstrip()

    with open(output_tf_path, "a") as f:
        f.write(output_block)

    print(f"'output.tf' generated at: {output_tf_path}")

def create_template_ids_variable_file(module_path):
    variable_tf_content = f'''variable {TEMPLATES_MAP_VAR_NAME} {{
  type        = map(any)
  default     = {{}}
  description = "Map of all template IDs passed to this module"
}}
'''
    # Ensure the directory exists
    os.makedirs(module_path, exist_ok=True)

    # Write the file
    file_path = os.path.join(module_path, "variables.tf")
    with open(file_path, "w") as f:
        f.write(variable_tf_content)

    print(f"Created 'variables.tf' in: {file_path}")

def update_template_ids_tf_file(file_path, template_id, entity_type, template_name):
    template_block_header = TEMPLATES_MAP_VAR_NAME
    new_entry = f'    "{template_id}" = {{ name = "{template_name}" }}'

    if not os.path.exists(file_path):
        print(f"File not found. Creating new: {file_path}")
        content = f'''output "{template_block_header}" {{
  value = {{
{new_entry}
  }}
}}
'''
        with open(file_path, 'w') as f:
            f.write(content)
        print(f"Created {file_path} with initial {TEMPLATES_MAP_VAR_NAME}.")
        return

    with open(file_path, 'r') as f:
        content = f.read()

    # Match existing template_ids block
    pattern = rf'(output\s+"{template_block_header}"\s*\{{[^}}]*value\s*=\s*\{{)([^}}]*)(\}}\s*\}})'
    match = re.search(pattern, content, re.DOTALL)

    if not match:
        # If not found, append the whole block
        updated_content = content + f'''\n\noutput "{template_block_header}" {{
  value = {{
{new_entry}
  }}
}}'''
        with open(file_path, 'w') as f:
            f.write(updated_content)
        print(f"Appended new output block to {file_path}.")
        return

    # Extract existing entries
    header, body, footer = match.groups()

    # Check if entry already exists
    entry_pattern = rf'"{re.escape(template_name)}"\s*='
    if re.search(entry_pattern, body):
        # Update existing entry
        body_lines = body.splitlines()
        updated_lines = []
        for line in body_lines:
            if re.search(entry_pattern, line):
                updated_lines.append(new_entry)
            else:
                updated_lines.append(line)
        new_body = '\n'.join(updated_lines)
        updated_block = f'{header}{new_body}{footer}'
        updated_content = re.sub(pattern, updated_block, content, flags=re.DOTALL)
        print(f"Updated existing entry '{template_name}' in {file_path}")
    else:
        # Append new entry
        new_body = body + '\n' + new_entry
        updated_block = f'{header}{new_body}{footer}'
        updated_content = re.sub(pattern, updated_block, content, flags=re.DOTALL)
        print(f"Added new entry '{template_name}' to {file_path}")

    # Write back to file
    with open(file_path, 'w') as f:
        f.write(updated_content)
    print(f"Saved changes to {file_path}")

def validate_template_creation(project_dir, template_resource, entity_type, template_name):
    instances = template_resource.get("instances", [])
    attributes = instances[0].get("attributes", {})
    parent_template_id = attributes["parent_template_id"]
    if not parent_template_id:
        return
    
    # if parent_template_id exists:
    parent_template_resource = get_template_resource_by_id(parent_template_id)
    if parent_template_resource is None:
        # Removing template resource from state before raising error.
        command = ["terraform", "state", "rm", get_full_template_name(entity_type, template_name)]
        subprocess.run(command, check=True)

        remove_module_from_main(f"{project_dir}/modules/templates", entity_type)

        raise ValueError(
            f"Failed to generate template '{template_name}': missing parent with ID {parent_template_id}. "
            f"Parent templates must be generated before their children."
        )

# Scripts run from an env folder (e.g. envs/dev), two levels below the project root
PROJECT_DIR = os.path.join(os.pardir, os.pardir)

def run_generate_tfvars():
    subprocess.run(["python3", os.path.join(CURRENT_PATH, "generate_biot_templates_tfvars.py")], check=True)

def get_template_tf_path(entity_type, template_name):
    return os.path.join(PROJECT_DIR, "modules", "templates", entity_type, f"{template_name}.tf")

def read_managed_templates():
    """Returns {template_id: terraform_address} for the templates in the env's terraform.tfstate"""
    managed = {}
    if not os.path.exists("terraform.tfstate"):
        return managed

    with open("terraform.tfstate", "r") as f:
        state = json.load(f)

    for resource in state.get("resources", []):
        if resource.get("type") != RESOURCE_TYPE or resource.get("mode") != "managed":
            continue
        prefix = f"{resource['module']}." if resource.get("module") else ""
        for instance in resource.get("instances", []):
            template_id = instance.get("attributes", {}).get("id")
            if template_id:
                managed[template_id] = f"{prefix}{RESOURCE_TYPE}.{resource['name']}"

    return managed

def prepare_template_modules(entity_types):
    """
    Creates the templates module and the modules of the given entity types if missing, then runs `terraform init`
    once if any of them isn't installed yet - Terraform must install a module before importing into it
    """
    templates_dir = os.path.join(PROJECT_DIR, "modules", "templates")
    # Creating templates module if not exist
    is_templates_module_created = create_module_if_not_exist(templates_dir)
    # Adding the templates module to the current dir main.tf
    if is_templates_module_created:
        add_module_to_main("./", "templates", "../../modules/templates")

    for entity_type in entity_types:
        # Creating the entity-type module if not exist
        is_entity_type_module_created = create_module_if_not_exist(f"{templates_dir}/{entity_type}", include_main=False)
        # Adding the entity-type module to the templates module's main.tf
        if is_entity_type_module_created:
            add_module_to_main(templates_dir, entity_type, f"./{entity_type}")

    if not all(is_module_installed(f"templates.{entity_type}") for entity_type in entity_types):
        run_terraform_init()

# Written by import_templates() and deleted right after
IMPORTS_FILE = "templates_scripts_imports.tf"
GENERATED_FILE = "templates_scripts_generated.tf"
PLAN_FILE = "templates_scripts_imports.tfplan"

def _run_terraform(args):
    result = subprocess.run(["terraform", *args, "-no-color"], capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout).strip())
    return result.stdout

def import_templates(templates):
    """
    Imports templates into the env's state in a single Terraform run, then writes their .tf files.
    templates is a list of (entity_type, template_name), parents before their children.

    Import blocks can't target a module with generated config, so the templates are imported at the env root with
    config Terraform generates, the saved plan is applied only if it holds nothing but these imports, and the state
    is then moved to the module addresses - which is local and needs no BioT login.
    """
    if not templates:
        return

    prepare_template_modules(sorted({entity_type for entity_type, _ in templates}))
    temp_addresses = [f"{RESOURCE_TYPE}.templates_scripts_import_{index}" for index in range(len(templates))]

    with open(IMPORTS_FILE, "w") as f:
        f.write("# Temporary file written by scripts/templates - safe to delete.\n\n")
        for address, (entity_type, template_name) in zip(temp_addresses, templates):
            f.write(f'import {{\n  to = {address}\n  id = {json.dumps(f"{entity_type}:{template_name}")}\n}}\n\n')

    moved = False
    try:
        print(f"Planning the import of {len(templates)} template(s)...")
        _run_terraform(["plan", "-input=false", "-refresh=false", f"-generate-config-out={GENERATED_FILE}"])
        # Same as the ABAC scripts: Terraform names the provider by its registry name, which envs don't declare
        with open(GENERATED_FILE, "r") as f:
            generated = re.sub(r"^\s*provider\s*=\s*biot-gen2\s*\n", "", f.read(), flags=re.MULTILINE)
        with open(GENERATED_FILE, "w") as f:
            f.write(generated)

        _run_terraform(["plan", "-input=false", "-refresh=false", f"-out={PLAN_FILE}"])
        plan = json.loads(_run_terraform(["show", "-json", PLAN_FILE]))
        other_changes = []
        imports = 0
        for change in plan.get("resource_changes", []):
            actions = change["change"]["actions"]
            if "importing" in change["change"] and actions == ["no-op"]:
                imports += 1
            elif actions != ["no-op"]:
                other_changes.append(f"{change['address']} ({', '.join(actions)})")
        if other_changes:
            raise RuntimeError("Nothing was imported - the plan has changes other than these imports. Apply or revert "
                               "them first:\n" + "\n".join(f"   - {c}" for c in other_changes))
        if imports != len(templates):
            raise RuntimeError(f"Nothing was imported - expected {len(templates)} import(s) in the plan but found {imports}.")

        print(f"Importing {imports} template(s)...")
        _run_terraform(["apply", "-input=false", PLAN_FILE])

        # state mv always writes a timestamped backup - those from these moves are removed once all succeed, since
        # apply already saved the state from before the import as terraform.tfstate.backup
        backups_before = set(glob.glob("terraform.tfstate.*.backup"))
        for address, (entity_type, template_name) in zip(temp_addresses, templates):
            _run_terraform(["state", "mv", address, get_full_template_name(entity_type, template_name)])
        moved = True
        for path in set(glob.glob("terraform.tfstate.*.backup")) - backups_before:
            os.remove(path)
    finally:
        # The generated config is kept only if the templates were imported but not all moved, since removing it
        # would make the next plan destroy the templates still at the temporary addresses
        cleanup = [IMPORTS_FILE, PLAN_FILE] + ([GENERATED_FILE] if moved or not _in_state(temp_addresses) else [])
        for path in cleanup:
            if os.path.exists(path):
                os.remove(path)

    for entity_type, template_name in templates:
        template_resource = get_template_resource(entity_type, template_name)
        validate_template_creation(PROJECT_DIR, template_resource, entity_type, template_name)
        write_tf_file(PROJECT_DIR, template_resource, entity_type, template_name)

def _in_state(addresses):
    result = subprocess.run(["terraform", "state", "list", "-no-color"], capture_output=True, text=True)
    return bool(set(addresses) & set(result.stdout.split()))

def is_module_installed(module_key):
    """Whether `terraform init` already installed the module, per .terraform/modules/modules.json (e.g. templates.caregiver)"""
    manifest_path = os.path.join(".terraform", "modules", "modules.json")
    if not os.path.exists(manifest_path):
        return False

    with open(manifest_path, "r") as f:
        manifest = json.load(f)

    return any(module.get("Key") == module_key for module in manifest.get("Modules", []))

def refresh_templates(templates):
    """
    Updates managed templates' state from BioT in a single Terraform run and rewrites their .tf files from it.
    templates is a list of (entity_type, template_name, terraform_address). Returns the ones no longer in BioT.
    """
    if not templates:
        return []

    print(f"Refreshing {len(templates)} template(s)...")
    _run_terraform(["apply", "-refresh-only", "-auto-approve", "-input=false",
                    *[f"-target={address}" for _, _, address in templates]])

    missing = []
    for entity_type, template_name, _ in templates:
        template_resource = get_template_resource(entity_type, template_name)
        if template_resource is None:
            # Removed from the state by the refresh - its .tf file is left for the user to delete
            missing.append(f"{entity_type}:{template_name}")
            continue
        write_tf_file(PROJECT_DIR, template_resource, entity_type, template_name)
    return missing

# Written by write_template_references() in each entity-type module, and rewritten on every run
REFERENCES_FILE = "references.tf"
TEMPLATE_MODULE_FILES = ["main.tf", "providers.tf", "variables.tf", REFERENCES_FILE]

def _find_module_block(content, entity_type):
    """Returns (start, end) of the module block of an entity type in modules/templates/main.tf, or None"""
    from terraform_utils import find_closing
    match = re.search(rf'^module\s+"?{re.escape(entity_type)}"?\s*{{', content, re.MULTILINE)
    if not match:
        return None
    end = find_closing(content, match.end() - 1, "{", "}")
    return (match.start(), end + 1) if end is not None else None

def write_template_references():
    """
    Wires the templates that reference a template of another entity type, from the references in the template files.
    Each module's references.tf declares an input for every template it uses from another module and an output for
    every template another module uses, and modules/templates/main.tf passes one to the other. Each template gets its
    own input and output - a single map per module would make modules that reference each other a dependency cycle.
    """
    templates_dir = os.path.join(PROJECT_DIR, "modules", "templates")
    if not os.path.isdir(templates_dir):
        return
    entity_types = sorted(d for d in os.listdir(templates_dir) if os.path.isdir(os.path.join(templates_dir, d)))
    types_by_hcl_name = {_hcl_name(entity_type): entity_type for entity_type in entity_types}

    # The variable name is reference_variable_name(): <entity type>__<resource name>_id
    variable_pattern = re.compile(r"\bvar\.([A-Za-z0-9_]+?)__([A-Za-z0-9_-]+)_id\b")
    inputs = {entity_type: set() for entity_type in entity_types}  # {module: {(entity type, resource name)}}
    for entity_type in entity_types:
        for path in glob.glob(os.path.join(templates_dir, entity_type, "*.tf")):
            if os.path.basename(path) in TEMPLATE_MODULE_FILES:
                continue
            with open(path, "r") as f:
                for hcl_type, resource_name in variable_pattern.findall(f.read()):
                    if hcl_type in types_by_hcl_name:
                        inputs[entity_type].add((types_by_hcl_name[hcl_type], resource_name))

    outputs = {entity_type: set() for entity_type in entity_types}
    for used in inputs.values():
        for referenced_type, resource_name in used:
            outputs[referenced_type].add(resource_name)

    for entity_type in entity_types:
        blocks = [f'variable "{reference_variable_name(t, name)}" {{\n  type = string\n}}\n' for t, name in sorted(inputs[entity_type])]
        blocks += [f'output "{name}_id" {{\n  value = {RESOURCE_TYPE}.{name}.id\n}}\n' for name in sorted(outputs[entity_type])]
        path = os.path.join(templates_dir, entity_type, REFERENCES_FILE)
        if blocks:
            with open(path, "w") as f:
                f.write("# Written by scripts/templates - wires the templates referenced across entity types. "
                        "Rewritten on every run, do not edit.\n\n" + "\n".join(blocks))
        elif os.path.exists(path):
            os.remove(path)

    main_tf_path = os.path.join(templates_dir, "main.tf")
    if not os.path.exists(main_tf_path):
        return
    with open(main_tf_path, "r") as f:
        content = f.read()
    for entity_type in entity_types:
        span = _find_module_block(content, entity_type)
        if span is None:
            continue
        lines = [
            f"module {entity_type} {{",
            f'    source = "./{entity_type}"',
            f"    {TEMPLATES_MAP_VAR_NAME} = var.{TEMPLATES_MAP_VAR_NAME}",
        ]
        lines += [f"    {reference_variable_name(t, name)} = module.{t}.{name}_id" for t, name in sorted(inputs[entity_type])]
        content = content[:span[0]] + "\n".join(lines) + "\n}" + content[span[1]:]
    with open(main_tf_path, "w") as f:
        f.write(content)
