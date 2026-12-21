# Changelog

## [1.3.3] - 2026-12-21

### Changed
- [SOFT-10063] Updated BioT's provider source to 1.3.3, which fixes high-severity vulnerabilities in the provider's dependencies. It also includes provider 1.3.2's fix for creating or updating a template whose text attribute has a digits-only default value (e.g. `"999999"`), which failed with a type mismatch

## [1.3.2] - 2026-12-14

### Breaking Change
- Templates now reference other templates (parent and referenced templates) directly in Terraform instead of looking up `biot_templates_map`, except for templates that reference each other in a loop. To update a project generated with an earlier version, run `init_templates.py --refresh` on dev

### Added
- Updated BioT's provider source to 1.3.1

### Fixed
- [SOFT-10044] Fixed `create_env.py` failures when the new environment is missing templates or ABAC objects that dev has, or has ABAC objects that differ from dev

## [1.3.1] - 2026-11-26

### Changed
- [SOFT-9953] `create_env.py` accepts only letters, digits, `-` and `_` in the environment name
- [SOFT-9953] `generate_biot_templates_tfvars.py` always writes `biot_templates.auto.tfvars` in the current environment folder; the file path argument is removed

### Fixed
- [SOFT-9953] Generated templates no longer set `allowed_extensions` on built-in attributes, which the provider treats as read-only

## [1.3.0] - 2026-11-24

### Added
- Updated BioT's provider source to 1.3.0
- Support for portal builder views - `scripts/portal_views/init_portal_views.py` imports them into `modules/portal_views`
- `create_env.py` adds `module "portal_views"` to new environments when `modules/portal_views` exists

### Changed
- The Terraform helpers shared by the ABAC and portal view scripts moved to `scripts/terraform_utils.py`

## [1.1.0] - 2026-10-07

### Added
- Updated BioT's provider source to 1.1.0
- Support for ABAC actions, conditions and rules - `scripts/abac/init_abac.py` imports them into `modules/abac`
- Requires Terraform 1.14+

### Changed
- Template scripts moved to `scripts/templates/`
- `generate_template.py` is deprecated - use `init_templates.py --type=<entity-type> --name=<template-name>` instead
- `init_templates.py` can be re-run, and supports `--refresh` to update templates changed in the BioT Console (instead of the requirement to delete and re-import like the previous version)

## [1.0.5] - 2026-09-14

### Added
- Updated BioT's provider source to 1.0.10
    - Added `ui_configuration` to template attributes for configuring date/date-time display style
    - Added branding category to organization template, with read-only `public_access` on built-in attributes
    - Fixed "Provider produced inconsistent result after apply" error on the `validation.unique` attribute

## [1.0.4] - 2026-06-03

### Added
- Updated BioT's provider source to 1.0.7

## [1.0.3] - 2026-01-28

### Added
- Updated BioT's provider source to 1.0.3

## [1.0.2] - 2025-11-26

### Added
- Updated BioT's provider source to 1.0.2
- Updated generate_template python script to handle default_values as jsonencoded when needed.

## [1.0.1] - 2025-11-24

### Added
- Updated BioT's provider source to 1.0.1
- Fixed python scripts to use the main.tf to determine the provider's version


## [1.0.0] - 2025-10-05
- Initial version of the BioT Terraform Sample Project
- Support for managing BioT templates via Terraform
- Scripts for environment creation and template management
- Dynamic required_providers extraction from main.tf files

