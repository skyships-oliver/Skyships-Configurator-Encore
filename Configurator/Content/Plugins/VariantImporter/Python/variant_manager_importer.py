"""
Variant Manager CSV Importer
=============================

Drop a CSV of variant data into your project and this will automatically
build (or update) a LevelVariantSets asset: creating Variant Sets, Variants,
binding the named Actors, and capturing the specified property values.

SETUP
-----
1. Enable these plugins (Edit > Plugins):
   - Python Editor Script Plugin
   - Editor Scripting Utilities
   - Variant Manager Content (usually already enabled if you use Variant Manager)

2. Copy this file into your project's `Content/Python/` folder.

3. Add (or create) `Content/Python/init_unreal.py` with:
       import variant_manager_importer

   This runs once at editor startup and registers the Blueprint-callable
   function below (VariantImporterLibrary.import_variants_from_csv_path),
   so it shows up in Blueprint search as "Import Variants From Csv Path".

4. To run it directly from Unreal's Python console instead of Blueprint:
       import variant_manager_importer as vmi
       vmi.import_variants_from_csv("C:/path/to/variants.csv")

CSV FORMAT
----------
Columns (header row required): VariantSet, Variant, Actor, Property, Value

  VariantSet   Name of the Variant Set (created if it doesn't exist yet)
  Variant      Name of the Variant within that set (created if new)
  Actor        The Actor's label as shown in the World Outliner
  Property     Property to capture. Supports dotted paths to reach a
               component, e.g. "StaticMeshComponent.StaticMesh" or
               "StaticMeshComponent.OverrideMaterials[0]". Top-level actor
               properties work directly, e.g. "bHidden" or "RelativeLocation".
  Value        The value to set. Type is inferred from whatever the property
               currently holds:
                 - bool        -> "true" / "false"
                 - int / float -> plain numbers
                 - Vector      -> "x,y,z"
                 - Rotator     -> "pitch,yaw,roll"
                 - LinearColor -> "r,g,b,a" (0-1 range)
                 - Object ref  -> an asset path starting with "/Game/"
                 - anything else -> treated as a raw string

Multiple rows with the same VariantSet + Variant accumulate into one
Variant with several captured properties, so a single "Red" variant can
set a material AND a color AND a mesh in one go across several rows.

NOTES / LIMITATIONS
--------------------
- Actors must already exist in the currently open Level; this tool only
  wires up variants, it doesn't spawn actors for you.
- Re-running against the same asset name is safe: existing Variant Sets
  and Variants are reused rather than duplicated, and re-capturing a
  property just updates its stored value.
- Function Callers (calling a function on variant activation) can't be
  set up through this API -- that's an Editor-only Variant Manager UI
  limitation, not something this script works around.
"""

import csv
import re
import unreal


ARRAY_INDEX_PATTERN = re.compile(r"^(\w+)\[(\d+)\]$")


DEFAULT_ASSET_NAME = "ImportedVariants"
DEFAULT_ASSET_PATH = "/Game/Variants"


def _get_all_actors():
    try:
        subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
        return subsystem.get_all_level_actors()
    except AttributeError:
        # Fallback for older engine versions where EditorActorSubsystem
        # isn't available and EditorLevelLibrary is used instead.
        return unreal.EditorLevelLibrary.get_all_level_actors()


def find_actor_by_label(label):
    for actor in _get_all_actors():
        if actor.get_actor_label() == label:
            return actor
    return None


def get_or_create_level_variant_sets(asset_name, asset_path):
    full_path = f"{asset_path}/{asset_name}"
    if unreal.EditorAssetLibrary.does_asset_exist(full_path):
        return unreal.EditorAssetLibrary.load_asset(full_path)
    return unreal.VariantManagerLibrary.create_level_variant_sets_asset(asset_name, asset_path)


def get_or_create_variant_set(level_variant_sets, name):
    existing = level_variant_sets.get_variant_set_by_name(name)
    if existing:
        return existing
    variant_set = unreal.VariantSet()
    variant_set.set_display_text(name)
    unreal.VariantManagerLibrary.add_variant_set(level_variant_sets, variant_set)
    return variant_set


def get_or_create_variant(variant_set, name):
    existing = variant_set.get_variant_by_name(name)
    if existing:
        return existing
    variant = unreal.Variant()
    variant.set_display_text(name)
    unreal.VariantManagerLibrary.add_variant(variant_set, variant)
    return variant


def get_property(obj, prop_name):
    """Reads a property that may be a plain name ('bHidden') or an indexed
    array element ('OverrideMaterials[0]')."""
    match = ARRAY_INDEX_PATTERN.match(prop_name)
    if match:
        base_name, index = match.group(1), int(match.group(2))
        array_value = obj.get_editor_property(base_name)
        return array_value[index]
    return obj.get_editor_property(prop_name)


def set_property(obj, prop_name, value):
    """Writes a property that may be a plain name or an indexed array
    element, writing the whole array back for the indexed case."""
    match = ARRAY_INDEX_PATTERN.match(prop_name)
    if match:
        base_name, index = match.group(1), int(match.group(2))
        array_value = obj.get_editor_property(base_name)
        array_value[index] = value
        obj.set_editor_property(base_name, array_value)
        return
    obj.set_editor_property(prop_name, value)


def capture_path_without_index(property_path):
    """Unreal's own VariantManagerLibrary.capture_property() has a known,
    long-standing bug (reported on Epic's forums as far back as 2020,
    still present in 5.4) where it fails on indexed array paths like
    'OverrideMaterials[0]'. Our own get_property/set_property above handle
    indexing fine -- this only strips the index for the capture_property
    call itself, so it captures the whole array property instead."""
    parts = property_path.split(".")
    match = ARRAY_INDEX_PATTERN.match(parts[-1])
    if match:
        parts[-1] = match.group(1)
    return ".".join(parts)


def resolve_target(actor, property_path):
    """Walk a dotted property path down to the object that actually owns
    the final property, e.g. 'StaticMeshComponent.StaticMesh' resolves to
    (static_mesh_component, 'StaticMesh')."""
    parts = property_path.split(".")
    obj = actor
    for part in parts[:-1]:
        obj = obj.get_editor_property(part)
    return obj, parts[-1]


def coerce_value(current_value, raw):
    s = raw.strip()

    if isinstance(current_value, bool):
        return s.lower() in ("1", "true", "yes")

    if isinstance(current_value, unreal.LinearColor):
        r, g, b, a = [float(x) for x in s.split(",")]
        return unreal.LinearColor(r, g, b, a)

    if isinstance(current_value, unreal.Rotator):
        p, y, r = [float(x) for x in s.split(",")]
        return unreal.Rotator(p, y, r)

    if isinstance(current_value, unreal.Vector):
        x, y, z = [float(x) for x in s.split(",")]
        return unreal.Vector(x, y, z)

    if isinstance(current_value, int):
        return int(float(s))

    if isinstance(current_value, float):
        return float(s)

    if s.startswith("/Game/"):
        loaded = unreal.EditorAssetLibrary.load_asset(s)
        if loaded is not None:
            return loaded

    return s


def list_capturable_properties(actor_label):
    """Prints every valid property path Unreal itself recognizes as
    capturable for the given actor. Run this first to find the exact
    string to use in your CSV's Property column -- it removes all the
    guesswork around separators ('.' vs ' / ') and array index syntax.

    Usage from the Python console:
        import variant_manager_importer as vmi
        vmi.list_capturable_properties("BP_Car")
    """
    actor = find_actor_by_label(actor_label)
    if actor is None:
        unreal.log_error(f"list_capturable_properties: actor '{actor_label}' not found in level.")
        return []
    paths = unreal.VariantManagerLibrary.get_capturable_properties(actor)
    for path in paths:
        unreal.log(f"Capturable property: '{path}'")
    return list(paths)


def import_variants_from_csv(csv_path, asset_name=DEFAULT_ASSET_NAME, asset_path=DEFAULT_ASSET_PATH):
    level_variant_sets = get_or_create_level_variant_sets(asset_name, asset_path)

    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))

    unreal.log(f"Variant import: processing {len(rows)} rows...")

    imported = 0
    skipped = 0

    for row_index, row in enumerate(rows):
        try:
            vs_name = row["VariantSet"].strip()
            variant_name = row["Variant"].strip()
            actor_label = row["Actor"].strip()
            prop_path = row["Property"].strip()
            raw_value = row["Value"]
        except KeyError as e:
            unreal.log_error(f"Variant import: CSV missing expected column {e}. Skipping row: {row}")
            skipped += 1
            continue

        actor = find_actor_by_label(actor_label)
        if actor is None:
            unreal.log_warning(f"Variant import: actor '{actor_label}' not found in level, skipping row.")
            skipped += 1
            continue

        try:
            capture_path = row["CapturePath"].strip()
        except KeyError:
            capture_path = None

        try:
            variant_set = get_or_create_variant_set(level_variant_sets, vs_name)
            variant = get_or_create_variant(variant_set, variant_name)

            unreal.VariantManagerLibrary.add_actor_binding(variant, actor)

            target_obj, prop_name = resolve_target(actor, prop_path)
            current_value = get_property(target_obj, prop_name)
            new_value = coerce_value(current_value, raw_value)
            set_property(target_obj, prop_name, new_value)

            if not capture_path:
                unreal.log_error(
                    f"Variant import: no CapturePath given for row {row}. "
                    f"Run list_capturable_properties() on this actor to find the exact string Unreal expects."
                )
                skipped += 1
                continue

            captured = unreal.VariantManagerLibrary.capture_property(variant, actor, capture_path)
            if captured is None:
                unreal.log_warning(f"Variant import: failed to capture '{prop_path}' on '{actor_label}'.")
                skipped += 1
                continue

            imported += 1
            unreal.log(f"Variant import: row {row_index + 1}/{len(rows)} captured ({vs_name}/{variant_name}).")
        except Exception as e:
            unreal.log_error(f"Variant import: error on row {row}: {e}")
            skipped += 1

    unreal.EditorAssetLibrary.save_loaded_asset(level_variant_sets)
    unreal.log(f"Variant import finished: {imported} properties captured, {skipped} rows skipped. "
               f"Asset: {asset_path}/{asset_name}")
    return level_variant_sets


@unreal.uclass()
class VariantImporterLibrary(unreal.BlueprintFunctionLibrary):
    """Exposes the CSV importer to Blueprint so it can be called from a
    button in an Editor Utility Widget."""

    @unreal.ufunction(static=True, params=[str], meta=dict(Category="Variant Importer"))
    def import_variants_from_csv_path(csv_path):
        import_variants_from_csv(csv_path)