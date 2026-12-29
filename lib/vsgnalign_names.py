# -*- coding: utf-8 -*-
"""
vsgnalign_names.py - Name Manager of the Vsgn-Utility extension.
Author: Tu Thanh Nhan

Review and batch-rename, in one modeless window:
    Views           View Name, Title on Sheet
    View Templates  Name
    Sheets          Sheet Number, Sheet Name
    Families        Family Name (loadable and in-place families)
    Dimension Styles  Style Name (with the number of dimensions using each)

Edits are staged in the grid (find & replace, prefix, suffix, letter case or
typing in the "New" cell), checked before anything is written (empty names,
characters Revit refuses, names that would clash), then applied in ONE
transaction, so a single Ctrl+Z in Revit undoes the whole rename.

Every action that reads or changes the model runs through an ExternalEvent.
Compatible with Revit 2017 - 2026 (IronPython 2.7 and CPython 3 engines).
"""

import re

import clr
try:
    clr.AddReference("System.Data")
except Exception:
    pass

from Autodesk.Revit.DB import (
    FilteredElementCollector, View, ViewSheet, ViewType, ViewSchedule, Family,
    Element, ElementType, BuiltInParameter, Transaction, TransactionGroup, SubTransaction,
    ElementId, Viewport, Dimension, DimensionType,
)
from Autodesk.Revit.UI import IExternalEventHandler, ExternalEvent

from pyrevit import HOST_APP, revit, forms, script

from System import String, Boolean, Action, Int32
from System.Windows import Visibility, FlowDirection, SystemParameters, RoutedEventHandler
from System.Windows.Controls import CheckBox
from System.Windows.Controls.Primitives import ButtonBase
from System.Windows.Input import Key
from System.Windows.Media import FormattedText, Typeface, Brushes
from System.Globalization import CultureInfo
from System.Windows.Controls import (DataGridCell, DataGridCellInfo, DataGridEditingUnit,
                                     DataGridLength, DataGridLengthUnitType)
from System.Windows.Media import VisualTreeHelper
from System.Windows.Threading import DispatcherPriority
from System.Data import DataTable
from System.Collections.Generic import List

import System

try:
    unicode
except NameError:            # CPython engine
    unicode = str

__author__ = "Tu Thanh Nhan"

TITLE = "Vsgn-Utility - Name Manager"
CONFIG_SECTION = "VsgnAlign"

# Revit refuses these characters in element names, sheet numbers and sheet names
# (BuiltInFailures.GeneralFailures.CharactersNotAllowed).
BAD_CHARS = u"\\:{}[]|;<>?`~"

# object kind -> list of (field key, field label)
KINDS = [
    ("views", u"Views", [("view_name", u"View Name"), ("title", u"Title on Sheet")]),
    ("templates", u"View Templates", [("tpl_name", u"Name")]),
    # Sheets show number and name side by side; the field only says which one
    # the rules (Find / Replace / Prefix ...) work on.
    ("sheets", u"Sheets", [("sheet_name", u"Rules: Sheet Name"), ("sheet_number", u"Rules: Sheet Number")]),
    ("families", u"Families", [("family_name", u"Family Name")]),
    ("dimstyles", u"Dimension Styles", [("dim_name", u"Style Name")]),
]
ALL = u"(All)"
NONE_TPL = u"<None>"
SKIP_VIEW_TYPES = ("ProjectBrowser", "SystemBrowser", "Internal", "Undefined", "DrawingSheet")

# kinds with a "Used by" count: (delete button text, plural label)
USAGE_KINDS = {
    "templates": (u"Delete unused templates...", u"view template(s)"),
    "dimstyles": (u"Delete unused dim styles...", u"dimension style(s)"),
}

_WINDOW = None


# --------------------------------------------------------------------------
# Helpers (API context only)
# --------------------------------------------------------------------------
def _id_int(eid):
    try:
        return eid.Value          # Revit 2024+
    except Exception:
        return eid.IntegerValue


def _eid(value):
    try:
        return ElementId(value)
    except Exception:
        from System import Int64
        return ElementId(Int64(value))


def _ename(e):
    """Element name; ElementType.Name has no getter in some engines."""
    for getter in (lambda: e.Name,
                   lambda: Element.Name.GetValue(e),
                   lambda: Element.Name.__get__(e)):
        try:
            name = getter()
            if name is not None:
                return name
        except Exception:
            pass
    for bip in (BuiltInParameter.SYMBOL_NAME_PARAM, BuiltInParameter.ALL_MODEL_TYPE_NAME):
        try:
            p = e.get_Parameter(bip)
            if p is not None and p.AsString():
                return p.AsString()
        except Exception:
            pass
    return u""


def _set_ename(e, value):
    try:
        e.Name = value
        return
    except (AttributeError, TypeError):
        pass
    try:
        Element.Name.SetValue(e, value)
    except Exception:
        Element.Name.__set__(e, value)


def _pretty(text):
    """'FloorPlan' -> 'Floor Plan'."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", u" ", str(text))


def _view_type(v):
    try:
        return str(v.ViewType)
    except Exception:
        return u""


def _is_listed_view(v):
    if _view_type(v) in SKIP_VIEW_TYPES:
        return False
    if isinstance(v, ViewSchedule):
        for attr in ("IsTitleblockRevisionSchedule", "IsInternalKeynoteSchedule"):
            try:
                if getattr(v, attr):
                    return False
            except Exception:
                pass
    return True


def _category_name(e):
    try:
        cat = e.Category
        if cat is not None:
            return cat.Name
    except Exception:
        pass
    return u""


def _param_text(e, bip):
    try:
        p = e.get_Parameter(bip)
        if p is not None and not p.IsReadOnly:
            return p.AsString() or u""
    except Exception:
        pass
    return None


def collect(doc, kind, field):
    """Rows for one kind/field: dicts with id, group, detail, current, scope."""
    rows = []
    if kind in ("views", "templates"):
        want_tpl = kind == "templates"
        on_sheet = {}
        users = {}                     # template id -> names of the views using it
        if want_tpl:
            for v in FilteredElementCollector(doc).OfClass(View):
                try:
                    if v.IsTemplate:
                        continue
                    tid = v.ViewTemplateId
                    if tid is not None and tid != ElementId.InvalidElementId:
                        users.setdefault(_id_int(tid), []).append(v.Name)
                except Exception:
                    pass
        if not want_tpl:
            try:
                for vp in FilteredElementCollector(doc).OfClass(Viewport):
                    sh = doc.GetElement(vp.SheetId)
                    if sh is not None:
                        on_sheet[_id_int(vp.ViewId)] = (sh.SheetNumber,
                                                        u"{} - {}".format(sh.SheetNumber, sh.Name))
            except Exception:
                pass
        for v in FilteredElementCollector(doc).OfClass(View):
            if isinstance(v, ViewSheet) or bool(v.IsTemplate) != want_tpl or not _is_listed_view(v):
                continue
            vt = _view_type(v)
            tip, count = u"", 0
            if field == "title":
                current = _param_text(v, BuiltInParameter.VIEW_DESCRIPTION)
                if current is None:
                    continue
                detail, scope = v.Name, None
            else:
                current = v.Name
                detail, tip = u"", u""
                if want_tpl:
                    used = sorted(users.get(_id_int(v.Id), []), key=lambda n: n.lower())
                    n = len(used)
                    detail = u"Unused" if not n else u"{} view{}".format(n, u"" if n == 1 else u"s")
                    tip = u"Not used by any view" if not n else u"\n".join(
                        used[:40] + ([u"... and {} more".format(n - 40)] if n > 40 else []))
                    count = n
                else:
                    detail, tip = on_sheet.get(_id_int(v.Id), (u"Not on sheet", u"Not on sheet"))
                    count = 0
                scope = ("tpl" if want_tpl else "view", vt)
            tpl_id, tpl_name = -1, u""
            if not want_tpl:
                try:
                    tid = v.ViewTemplateId
                    if tid is not None and tid != ElementId.InvalidElementId:
                        tpl = doc.GetElement(tid)
                        tpl_id, tpl_name = _id_int(tid), (tpl.Name if tpl is not None else u"")
                except Exception:
                    pass
            rows.append(dict(id=_id_int(v.Id), group=_pretty(vt), detail=detail,
                             tip=tip if field != "title" else detail, count=count,
                             current=current, scope=scope, vtype=vt,
                             tpl_id=tpl_id, tpl_name=tpl_name))
    elif kind == "sheets":
        for s in FilteredElementCollector(doc).OfClass(ViewSheet):
            group = u"Placeholder" if getattr(s, "IsPlaceholder", False) else u"Sheet"
            name = _param_text(s, BuiltInParameter.SHEET_NAME)
            rows.append(dict(id=_id_int(s.Id), group=group, detail=u"",
                             current=name if name is not None else s.Name,
                             number=s.SheetNumber, scope=("sheetno",)))
    elif kind == "families":
        for f in FilteredElementCollector(doc).OfClass(Family):
            name = f.Name
            if not name:
                continue
            try:
                cat = f.FamilyCategory.Name if f.FamilyCategory is not None else u""
            except Exception:
                cat = u""
            try:
                n_types = f.GetFamilySymbolIds().Count
            except Exception:
                n_types = 0
            detail = (u"In-place" if getattr(f, "IsInPlace", False)
                      else u"{} type(s)".format(n_types))
            rows.append(dict(id=_id_int(f.Id), group=cat or u"(No category)", detail=detail,
                             current=name, scope=("family",)))
    elif kind == "types":
        for t in FilteredElementCollector(doc).WhereElementIsElementType():
            try:
                if not t.CanBeRenamed:
                    continue
            except Exception:
                pass
            name = _ename(t)
            if not name:
                continue
            fam = u""
            try:
                fam = t.FamilyName or u""
            except Exception:
                pass
            group = _category_name(t) or fam or u"(Other)"
            rows.append(dict(id=_id_int(t.Id), group=group, detail=fam, current=name,
                             scope=("type", group, fam)))
    elif kind == "dimstyles":
        # how many placed dimensions use each style, and in which views
        used = {}
        for d in FilteredElementCollector(doc).OfClass(Dimension):
            try:
                tid = _id_int(d.GetTypeId())
            except Exception:
                continue
            per_view = used.setdefault(tid, {})
            try:
                owner = doc.GetElement(d.OwnerViewId)
                vname = owner.Name if owner is not None else u"(model)"
            except Exception:
                vname = u"(model)"
            per_view[vname] = per_view.get(vname, 0) + 1
        for t in FilteredElementCollector(doc).OfClass(DimensionType):
            try:
                if not t.CanBeRenamed:
                    continue
            except Exception:
                pass
            name = _ename(t)
            if not name:
                continue
            try:
                group = _pretty(str(t.StyleType))
            except Exception:
                group = u"(Other)"
            fam = u""
            try:
                fam = t.FamilyName or u""
            except Exception:
                pass
            per_view = used.get(_id_int(t.Id), {})
            n = sum(per_view.values())
            detail = u"Unused" if not n else u"{} dim{}".format(n, u"" if n == 1 else u"s")
            views = sorted(per_view.items(), key=lambda kv: (-kv[1], kv[0].lower()))
            tip = u"Not used by any dimension" if not n else u"\n".join(
                [u"{}  ({})".format(v, c) for v, c in views[:40]] +
                ([u"... and {} more view(s)".format(len(views) - 40)] if len(views) > 40 else []))
            rows.append(dict(id=_id_int(t.Id), group=group, detail=detail, tip=tip, count=n,
                             current=name, scope=("dimtype", fam or group), vtype=group))
    return rows


def selected_ids(uidoc, kind):
    """Ids (int) of the listed kind that match the Revit / Project Browser selection."""
    doc = uidoc.Document
    out = set()
    try:
        ids = list(uidoc.Selection.GetElementIds())
    except Exception:
        return out
    for eid in ids:
        e = doc.GetElement(eid)
        if e is None:
            continue
        out.add(_id_int(eid))
        if kind in ("families", "types", "dimstyles"):
            tid = None
            try:
                tid = e.GetTypeId()
            except Exception:
                pass
            t = doc.GetElement(tid) if tid is not None and tid != ElementId.InvalidElementId else None
            if t is not None:
                out.add(_id_int(t.Id))
                try:
                    out.add(_id_int(t.Family.Id))
                except Exception:
                    pass
            try:
                out.add(_id_int(e.Family.Id))      # a selected family type
            except Exception:
                pass
    return out


def write_name(doc, kind, field, eid, value):
    e = doc.GetElement(_eid(eid))
    if e is None:
        raise Exception(u"element no longer exists")
    if field in ("view_name", "tpl_name", "family_name"):
        e.Name = value
    elif field == "title":
        e.get_Parameter(BuiltInParameter.VIEW_DESCRIPTION).Set(value)
    elif field == "sheet_number":
        e.SheetNumber = value
    elif field == "sheet_name":
        # SHEET_NAME may repeat between sheets; ViewSheet.Name may not.
        e.get_Parameter(BuiltInParameter.SHEET_NAME).Set(value)
    elif field in ("type_name", "dim_name"):
        _set_ename(e, value)


def read_name(doc, kind, field, eid):
    e = doc.GetElement(_eid(eid))
    if e is None:
        return None
    if field == "title":
        return _param_text(e, BuiltInParameter.VIEW_DESCRIPTION)
    if field == "sheet_number":
        return e.SheetNumber
    if field in ("type_name", "dim_name"):
        return _ename(e)
    return e.Name


UNIQUE_FIELDS = ("view_name", "tpl_name", "sheet_number", "family_name", "type_name", "dim_name")


def apply_renames(doc, kind, field, changes, progress=None):
    """changes: list of (id, old, new). Two passes (temporary names first) so
    names can be swapped (A -> B and B -> A). Returns (done, failures)."""
    done, failures = 0, []
    t = Transaction(doc, u"Vsgn-Utility - Rename {}".format(dict((k, l) for k, l, _ in KINDS)[kind]))
    t.Start()
    try:
        staged = []
        two_pass = field in UNIQUE_FIELDS and len(changes) > 1
        steps = len(changes) * (2 if two_pass else 1)
        step = 0
        if two_pass:
            for i, (eid, old, new) in enumerate(changes):
                step += 1
                if progress is not None and step % 25 == 0:
                    progress(step, steps)
                try:
                    write_name(doc, kind, field, eid, u"{}_vsgntmp{}".format(old, i))
                    staged.append((eid, old, new))
                except Exception as ex:
                    failures.append((old, new, ex))
        else:
            staged = list(changes)
        for eid, old, new in staged:
            step += 1
            if progress is not None and step % 25 == 0:
                progress(step, steps)
            try:
                write_name(doc, kind, field, eid, new)
                done += 1
            except Exception as ex:
                failures.append((old, new, ex))
                try:
                    write_name(doc, kind, field, eid, old)   # undo the temporary name
                except Exception:
                    pass
        t.Commit()
    except Exception:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        raise
    return done, failures


def list_templates(doc):
    """[(id int, name, view type)] of every view template, sorted by name."""
    out = []
    for v in FilteredElementCollector(doc).OfClass(View):
        try:
            if v.IsTemplate:
                out.append((_id_int(v.Id), v.Name, _view_type(v)))
        except Exception:
            pass
    out.sort(key=lambda t: t[1].lower())
    return out


def apply_templates(doc, changes):
    """changes: list of (view id, view name, template id or -1). Returns (done, failures)."""
    done, failures = 0, []
    t = Transaction(doc, u"Vsgn-Utility - Set View Templates")
    t.Start()
    try:
        for vid, vname, tid in changes:
            try:
                v = doc.GetElement(_eid(vid))
                new_id = ElementId.InvalidElementId if tid < 0 else _eid(tid)
                if new_id != ElementId.InvalidElementId and not v.IsValidViewTemplate(new_id):
                    raise Exception(u"template does not fit this view type")
                v.ViewTemplateId = new_id
                done += 1
            except Exception as ex:
                failures.append((vname, u"template", ex))
        t.Commit()
    except Exception:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        raise
    return done, failures


def apply_dim_swaps(doc, swaps, names):
    """swaps: {old style id: new style id}. Every dimension using an old style
    gets the new one. Returns (dims changed, failures)."""
    done, errors = 0, {}
    t = Transaction(doc, u"Vsgn-Utility - Replace dimension styles")
    t.Start()
    try:
        for d in FilteredElementCollector(doc).OfClass(Dimension):
            try:
                old = _id_int(d.GetTypeId())
            except Exception:
                continue
            new = swaps.get(old)
            if new is None:
                continue
            try:
                d.ChangeTypeId(_eid(new))
                done += 1
            except Exception as ex:
                n, first = errors.get(old, (0, ex))
                errors[old] = (n + 1, first)
        t.Commit()
    except Exception:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        raise
    failures = [(names.get(old, old), u"{} dim(s) kept".format(n), ex)
                for old, (n, ex) in errors.items()]
    return done, failures


def apply_sheet_renames(doc, changes, progress=None):
    """changes: list of (id, old_no, new_no, old_name, new_name). Numbers and
    names change in one transaction; numbers go through temporary values first
    so two sheets can swap numbers. Returns (done, failures)."""
    failures, ok = [], set()
    renum = [c for c in changes if c[1] != c[2]]
    rename = [c for c in changes if c[3] != c[4]]
    steps = max(2 * len(renum) + len(rename), 1)
    step = [0]

    def tick():
        step[0] += 1
        if progress is not None and step[0] % 25 == 0:
            progress(step[0], steps)

    t = Transaction(doc, u"Vsgn-Utility - Rename Sheets")
    t.Start()
    try:
        staged = []
        for i, (eid, old_no, new_no, _, _) in enumerate(renum):
            tick()
            if len(renum) == 1:
                staged.append((eid, old_no, new_no))
                continue
            try:
                write_name(doc, "sheets", "sheet_number", eid, u"{}_vsgntmp{}".format(old_no, i))
                staged.append((eid, old_no, new_no))
            except Exception as ex:
                failures.append((old_no, new_no, ex))
        for eid, old_no, new_no in staged:
            tick()
            try:
                write_name(doc, "sheets", "sheet_number", eid, new_no)
                ok.add(eid)
            except Exception as ex:
                failures.append((old_no, new_no, ex))
                try:
                    write_name(doc, "sheets", "sheet_number", eid, old_no)
                except Exception:
                    pass
        for eid, _, _, old_name, new_name in rename:
            tick()
            try:
                write_name(doc, "sheets", "sheet_name", eid, new_name)
                ok.add(eid)
            except Exception as ex:
                failures.append((old_name, new_name, ex))
        t.Commit()
    except Exception:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        raise
    return len(ok), failures


def open_or_select(uidoc, kind, eid):
    doc = uidoc.Document
    e = doc.GetElement(_eid(eid))
    if e is None:
        return u"Element no longer exists."
    if kind in ("views", "sheets"):
        uidoc.ActiveView = e
        return u"Opened '{}'.".format(e.Name)
    if kind == "templates":
        return u"View templates cannot be opened. Edit them in Manage > View Templates."
    if kind == "families":
        type_ids = set(_id_int(i) for i in e.GetFamilySymbolIds())
    else:
        type_ids = {eid}
    hits = List[ElementId]()
    for el in FilteredElementCollector(doc).WhereElementIsNotElementType():
        try:
            if _id_int(el.GetTypeId()) in type_ids:
                hits.Add(el.Id)
        except Exception:
            pass
    uidoc.Selection.SetElementIds(hits)
    if hits.Count:
        try:
            uidoc.ShowElements(hits)
        except Exception:
            pass
    return u"Selected {} placed element(s).".format(hits.Count)


# --------------------------------------------------------------------------
# Rules (pure Python, used from the UI thread)
# --------------------------------------------------------------------------
def apply_rules(name, find, repl, match_case, prefix, suffix, case):
    out = name
    if find:
        if match_case:
            out = out.replace(find, repl)
        else:
            out = re.sub(re.escape(find), lambda m: repl, out, flags=re.IGNORECASE)
    if prefix and not out.startswith(prefix):
        out = prefix + out
    if suffix and not out.endswith(suffix):
        out = out + suffix
    if case == u"UPPER CASE":
        out = out.upper()
    elif case == u"lower case":
        out = out.lower()
    elif case == u"Title Case":
        out = u" ".join(w[:1].upper() + w[1:].lower() for w in out.split(u" "))
    return out


def bad_chars(name):
    found = [c for c in name if c in BAD_CHARS or ord(c) < 32]
    return u"".join(sorted(set(found)))


# --------------------------------------------------------------------------
# ExternalEvent plumbing
# --------------------------------------------------------------------------
class _JobHandler(IExternalEventHandler):
    __namespace__ = "VsgnAlignNames"   # required by pythonnet 3 (CPython engine)

    def __init__(self):
        self.jobs = []
        self.on_error = None

    def Execute(self, uiapp):
        jobs, self.jobs = self.jobs, []
        for job in jobs:
            try:
                job(uiapp)
            except Exception as ex:
                if self.on_error is not None:
                    try:
                        self.on_error(ex)
                    except Exception:
                        pass

    def GetName(self):
        return "Vsgn-Utility Name Manager"


# --------------------------------------------------------------------------
# Window
# --------------------------------------------------------------------------
XAML = u"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Vsgn-Utility - Name Manager" Width="980" Height="700"
        MinWidth="760" MinHeight="520" WindowStartupLocation="CenterScreen"
        ShowInTaskbar="False" FontSize="12" ResizeMode="CanResizeWithGrip">
  <Window.Resources>
    <Style TargetType="Button">
      <Setter Property="Margin" Value="3"/>
      <Setter Property="Padding" Value="8,4"/>
    </Style>
    <Style TargetType="TextBox">
      <Setter Property="Margin" Value="3"/>
      <Setter Property="Height" Value="26"/>
      <Setter Property="VerticalAlignment" Value="Center"/>
      <Setter Property="VerticalContentAlignment" Value="Center"/>
    </Style>
    <Style TargetType="ComboBox">
      <Setter Property="Margin" Value="3"/>
      <Setter Property="Height" Value="26"/>
      <Setter Property="VerticalAlignment" Value="Center"/>
      <Setter Property="VerticalContentAlignment" Value="Center"/>
    </Style>
    <Style TargetType="CheckBox">
      <Setter Property="Margin" Value="6,3"/>
      <Setter Property="VerticalAlignment" Value="Center"/>
    </Style>
    <Style TargetType="TextBlock">
      <Setter Property="VerticalAlignment" Value="Center"/>
      <Setter Property="Margin" Value="0,0,2,0"/>
    </Style>
  </Window.Resources>
  <Grid Margin="10">
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>

    <Grid Grid.Row="0">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="Auto"/><ColumnDefinition Width="150"/>
        <ColumnDefinition Width="Auto"/><ColumnDefinition Width="140"/>
        <ColumnDefinition Width="Auto"/><ColumnDefinition Width="190"/>
        <ColumnDefinition Width="Auto"/><ColumnDefinition Width="*"/>
        <ColumnDefinition Width="Auto"/>
      </Grid.ColumnDefinitions>
      <TextBlock Grid.Column="0" Text="Object:"/>
      <ComboBox Grid.Column="1" x:Name="cb_kind"/>
      <TextBlock Grid.Column="2" Text="  Field:"/>
      <ComboBox Grid.Column="3" x:Name="cb_field"/>
      <TextBlock Grid.Column="4" Text="  Group:"/>
      <ComboBox Grid.Column="5" x:Name="cb_group"/>
      <TextBlock Grid.Column="6" Text="  Search:"/>
      <TextBox Grid.Column="7" x:Name="tb_search"/>
      <Button Grid.Column="8" x:Name="btn_refresh" Content="Refresh" Height="26" VerticalAlignment="Center" Padding="8,0"/>
    </Grid>

    <StackPanel Grid.Row="1" Orientation="Horizontal" Margin="0,2,0,4">
      <CheckBox x:Name="chk_selected" Content="Only items selected in Revit / Project Browser"/>
      <CheckBox x:Name="chk_changed" Content="Only rows that will change"/>
      <Button x:Name="btn_check_all" Content="Check all"/>
      <Button x:Name="btn_check_none" Content="Uncheck all"/>
      <CheckBox x:Name="chk_autofit" Content="Auto-fit columns" Margin="14,0,6,0" IsChecked="True"
                ToolTip="Size every column to its longest text after loading, and widen the window if needed"/>
      <Button x:Name="btn_fit" Content="Fit now"/>
      <Button x:Name="btn_del_unused" Content="Delete unused templates..." Margin="14,3,3,3"
              Foreground="#B3261E" Visibility="Collapsed"
              ToolTip="Delete the view templates no view uses (checked rows only, or every unused row shown when none are checked)"/>
    </StackPanel>

    <DataGrid Grid.Row="2" x:Name="grid" AutoGenerateColumns="False" CanUserAddRows="False"
              CanUserDeleteRows="False" SelectionMode="Extended" HeadersVisibility="Column"
              GridLinesVisibility="Horizontal" HorizontalGridLinesBrush="#E6E6E6"
              EnableRowVirtualization="True">
      <DataGrid.CellStyle>
        <Style TargetType="DataGridCell">
          <Setter Property="Background" Value="Transparent"/>
          <Setter Property="BorderThickness" Value="0"/>
          <Style.Triggers>
            <Trigger Property="IsSelected" Value="True">
              <Setter Property="Background" Value="Transparent"/>
              <Setter Property="Foreground" Value="Black"/>
              <Setter Property="BorderBrush" Value="#3B7DDD"/>
              <Setter Property="BorderThickness" Value="0,1"/>
            </Trigger>
          </Style.Triggers>
        </Style>
      </DataGrid.CellStyle>
      <DataGrid.RowStyle>
        <Style TargetType="DataGridRow">
          <Style.Triggers>
            <DataTrigger Binding="{Binding Used}" Value="True">
              <Setter Property="Background" Value="#E6F4E8"/>
            </DataTrigger>
            <Trigger Property="IsSelected" Value="True">
              <Setter Property="Background" Value="#DCEBFA"/>
            </Trigger>
            <DataTrigger Binding="{Binding State}" Value="done">
              <Setter Property="Background" Value="#DDF3E2"/>
            </DataTrigger>
            <DataTrigger Binding="{Binding State}" Value="change">
              <Setter Property="Background" Value="#FFF6D8"/>
            </DataTrigger>
            <DataTrigger Binding="{Binding State}" Value="error">
              <Setter Property="Background" Value="#FBE0DD"/>
            </DataTrigger>
          </Style.Triggers>
        </Style>
      </DataGrid.RowStyle>
      <DataGrid.Columns>
        <DataGridTemplateColumn Header="" Width="30">
          <DataGridTemplateColumn.CellTemplate>
            <DataTemplate>
              <CheckBox HorizontalAlignment="Center" Margin="0"
                        IsChecked="{Binding Sel, UpdateSourceTrigger=PropertyChanged}"/>
            </DataTemplate>
          </DataGridTemplateColumn.CellTemplate>
        </DataGridTemplateColumn>
        <DataGridTextColumn x:Name="col_group" Header="Group" Width="130" IsReadOnly="True" Binding="{Binding Group}"/>
        <DataGridTextColumn x:Name="col_detail" Header="Detail" Width="150" IsReadOnly="True" Binding="{Binding Detail}">
          <DataGridTextColumn.ElementStyle>
            <Style TargetType="TextBlock">
              <Setter Property="ToolTip" Value="{Binding DetailTip}"/>
            </Style>
          </DataGridTextColumn.ElementStyle>
        </DataGridTextColumn>
        <DataGridTextColumn x:Name="col_curno" Header="Current number" Width="110" IsReadOnly="True" Binding="{Binding CurNo}" Visibility="Collapsed"/>
        <DataGridTextColumn x:Name="col_newno" Header="New number" Width="120" Binding="{Binding NewNo, UpdateSourceTrigger=PropertyChanged}" Visibility="Collapsed"/>
        <DataGridTextColumn x:Name="col_cur" Header="Current name" Width="*" IsReadOnly="True" Binding="{Binding Current}"/>
        <DataGridTextColumn x:Name="col_swap" Header="Replace dims with (double-click)" Width="180" IsReadOnly="True" Binding="{Binding SwapShow}" Visibility="Collapsed"/>
        <DataGridTextColumn x:Name="col_new" Header="New name (double-click to type)" Width="*" Binding="{Binding New, UpdateSourceTrigger=PropertyChanged}"/>
        <DataGridTextColumn x:Name="col_tpl" Header="View template" Width="160" IsReadOnly="True" Binding="{Binding CurTpl}" Visibility="Collapsed"/>
        <DataGridTextColumn x:Name="col_newtpl" Header="View template (double-click to change)" Width="200" IsReadOnly="True" Binding="{Binding TplShow}" Visibility="Collapsed"/>
        <DataGridTextColumn x:Name="col_check" Header="Check" Width="150" IsReadOnly="True" Binding="{Binding Status}"/>
      </DataGrid.Columns>
    </DataGrid>

    <GroupBox Grid.Row="3" Header="Rename rules (checked rows; if none are checked, every row in the list)" Margin="0,6,0,0" Padding="4">
      <Grid>
        <Grid.ColumnDefinitions>
          <ColumnDefinition Width="Auto"/><ColumnDefinition Width="*"/>
          <ColumnDefinition Width="Auto"/><ColumnDefinition Width="*"/>
          <ColumnDefinition Width="Auto"/>
        </Grid.ColumnDefinitions>
        <Grid.RowDefinitions>
          <RowDefinition Height="Auto"/><RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>
        <TextBlock Grid.Row="0" Grid.Column="0" Text="Find:"/>
        <TextBox Grid.Row="0" Grid.Column="1" x:Name="tb_find"/>
        <TextBlock Grid.Row="0" Grid.Column="2" Text="  Replace with:"/>
        <TextBox Grid.Row="0" Grid.Column="3" x:Name="tb_repl"/>
        <CheckBox Grid.Row="0" Grid.Column="4" x:Name="chk_case" Content="Match case" IsChecked="True"/>
        <TextBlock Grid.Row="1" Grid.Column="0" Text="Prefix:"/>
        <TextBox Grid.Row="1" Grid.Column="1" x:Name="tb_prefix"/>
        <TextBlock Grid.Row="1" Grid.Column="2" Text="  Suffix:"/>
        <TextBox Grid.Row="1" Grid.Column="3" x:Name="tb_suffix"/>
        <ComboBox Grid.Row="1" Grid.Column="4" x:Name="cb_case" Width="120"/>
      </Grid>
    </GroupBox>

    <Grid Grid.Row="4" Margin="0,6,0,0">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="Auto"/><ColumnDefinition Width="Auto"/>
        <ColumnDefinition Width="Auto"/><ColumnDefinition Width="*"/>
        <ColumnDefinition Width="Auto"/>
      </Grid.ColumnDefinitions>
      <Button Grid.Column="0" x:Name="btn_preview" Content="Preview rules"/>
      <Button Grid.Column="1" x:Name="btn_reset" Content="Reset"/>
      <ProgressBar Grid.Column="2" x:Name="pbar" Width="180" Height="14" Margin="10,0"
                   VerticalAlignment="Center" Minimum="0" Maximum="100" Value="0"/>
      <TextBlock Grid.Column="3" x:Name="status" Margin="6,0" TextWrapping="Wrap" Foreground="#555555"/>
      <Button Grid.Column="4" x:Name="btn_apply" Content="Apply to model" FontWeight="Bold" Padding="16,6"/>
    </Grid>
  </Grid>
</Window>
"""


def _like(text):
    """Escape text for a DataView LIKE pattern."""
    out = []
    for ch in text:
        if ch in u"[]%*":
            out.append(u"[" + ch + u"]")
        elif ch == u"'":
            out.append(u"''")
        else:
            out.append(ch)
    return u"".join(out)


class NameManager(forms.WPFWindow):
    def __init__(self, uiapp, handler, event):
        forms.WPFWindow.__init__(self, XAML, literal_string=True)
        self.uiapp = uiapp
        self.handler = handler
        self.event = event
        self.handler.on_error = lambda ex: self.say(u"Error: {}".format(ex))
        self.cfg = script.get_config(CONFIG_SECTION)
        self._busy = False
        self._scopes = {}
        self._kind_index = 0
        self._applied = {}      # id -> values written by the last Apply (green rows)
        self._templates = []    # (id, name, view type) of every view template

        self.table = DataTable("names")
        for col, typ in (("Sel", Boolean), ("Id", String), ("Group", String), ("Detail", String),
                         ("Current", String), ("New", String), ("CurNo", String), ("NewNo", String),
                         ("CurTpl", String), ("NewTpl", String), ("CurTplId", String),
                         ("NewTplId", String), ("VType", String), ("TplShow", String),
                         ("SwapId", String), ("SwapShow", String),
                         ("DetailTip", String), ("DetailNum", Int32), ("Used", Boolean),
                         ("Status", String),
                         ("State", String), ("Scope", String), ("InSel", Boolean)):
            self.table.Columns.Add(col, clr.GetClrType(typ))
        self.table.ColumnChanged += self.on_column_changed
        self.view = self.table.DefaultView
        self.c("grid").ItemsSource = self.view

        for key, label, _ in KINDS:
            self.c("cb_kind").Items.Add(label)
        for label in (u"Keep case", u"UPPER CASE", u"lower case", u"Title Case"):
            self.c("cb_case").Items.Add(label)
        self.c("cb_case").SelectedIndex = 0
        self.c("cb_kind").SelectedIndex = 0
        self._fill_fields()

        self.c("cb_kind").SelectionChanged += self.on_kind_changed
        self.c("cb_field").SelectionChanged += self.on_field_changed
        self.c("cb_group").SelectionChanged += self.on_filter_changed
        self.c("tb_search").TextChanged += self.on_filter_changed
        self.c("chk_changed").Click += self.on_filter_changed
        self.c("chk_selected").Click += self.on_refresh
        self.c("btn_refresh").Click += self.on_refresh
        self.c("btn_check_all").Click += lambda s, e: self.check_visible(True)
        self.c("btn_check_none").Click += lambda s, e: self.check_visible(False)
        self.c("btn_preview").Click += self.on_preview
        self.c("btn_reset").Click += self.on_reset
        self.c("btn_apply").Click += self.on_apply
        self.c("grid").PreviewMouseDoubleClick += self.on_double_click
        self.c("grid").CellEditEnding += self.on_cell_edit_ending
        self.table.ColumnChanged += self.on_tpl_changed
        self.c("btn_fit").Click += lambda s, e: self.autofit(force=True)
        self.c("btn_del_unused").Click += self.on_delete_unused
        # ticking a box inside a multi-row selection ticks the whole selection
        self._sel_snapshot = []
        self.c("grid").PreviewMouseLeftButtonDown += self.on_grid_mouse_down
        self.c("grid").AddHandler(ButtonBase.ClickEvent, RoutedEventHandler(self.on_grid_click), True)
        self.c("grid").PreviewKeyDown += self.on_grid_key
        self.c("chk_autofit").Click += lambda s, e: self._save_ui() or self.autofit()
        self._restore_ui()
        self.Closed += self.on_closed

        self.load(uiapp)   # constructed inside the command -> valid API context

    # ---------------------------------------------------------------- basics
    def c(self, name):
        return self.FindName(name)

    def say(self, text):
        self.c("status").Text = text

    def kind(self):
        return KINDS[max(self.c("cb_kind").SelectedIndex, 0)][0]

    def field(self):
        fields = KINDS[max(self.c("cb_kind").SelectedIndex, 0)][2]
        return fields[max(self.c("cb_field").SelectedIndex, 0)][0]

    def progress(self, done, total):
        """Move the progress bar and let WPF repaint (work runs on Revit's UI thread)."""
        bar = self.c("pbar")
        if total <= 0:
            bar.IsIndeterminate, bar.Value = False, 0
        elif done < 0:
            bar.IsIndeterminate = True
        else:
            bar.IsIndeterminate = False
            bar.Value = 100.0 * done / total
        try:
            self.Dispatcher.Invoke(Action(lambda: None), DispatcherPriority.Background)
        except Exception:
            pass

    def post(self, job, message=u"Working..."):
        self.say(message)
        self.handler.jobs.append(job)
        self.event.Raise()

    # ---------------------------------------------------------------- column fit
    _FIT = (("col_group", "Group"), ("col_detail", "Detail"), ("col_curno", "CurNo"),
            ("col_newno", "NewNo"), ("col_cur", "Current"), ("col_new", "New"),
            ("col_newtpl", "TplShow"), ("col_swap", "SwapShow"), ("col_check", "Status"))

    def _text_width(self, text, typeface, size):
        try:
            ft = FormattedText(text, CultureInfo.CurrentUICulture, FlowDirection.LeftToRight,
                               typeface, size, Brushes.Black)
            return ft.WidthIncludingTrailingWhitespace
        except Exception:
            return len(text) * size * 0.62

    def autofit(self, force=False):
        """Size each visible column to its longest text (all rows, not only
        the rows on screen), then widen the window if the columns need it."""
        if not force and not self.c("chk_autofit").IsChecked:
            return
        grid = self.c("grid")
        typeface = Typeface(grid.FontFamily, grid.FontStyle, grid.FontWeight, grid.FontStretch)
        size = grid.FontSize
        rows = list(self.table.Rows)
        total = 30.0                                  # checkbox column
        for col_name, field in self._FIT:
            col = self.c(col_name)
            if col.Visibility != Visibility.Visible:
                continue
            widest = self._text_width(unicode(col.Header), typeface, size) + 18   # header + sort arrow
            seen = set()
            for r in rows:
                v = r[field]
                if v is None or v is System.DBNull.Value:
                    continue
                v = unicode(v)
                if v in seen:
                    continue
                seen.add(v)
                w = self._text_width(v, typeface, size)
                if w > widest:
                    widest = w
            width = min(max(widest + 16, 50), 520)
            if field in ("New", "NewNo"):
                width += 12                            # room to keep typing
            if col_name == "col_check":
                # longest status text it can show, then let it fill the rest
                longest = max(self._text_width(t, typeface, size) for t in (
                    u"Rename + template", u"Number + name", u"Leading/trailing space",
                    u"Number already used"))
                width = max(width, longest + 20)
                col.MinWidth = width
                col.Width = DataGridLength(1, DataGridLengthUnitType.Star)
            else:
                col.Width = DataGridLength(width)
            total += width
        # widen the window when the columns do not fit, within the screen
        need = total + 60                              # scrollbar + borders + margins
        current = self.ActualWidth if self.ActualWidth > 0 else self.Width
        if need > current:
            area = SystemParameters.WorkArea
            new_w = min(need, area.Width)
            if self.Left + new_w > area.Right:
                self.Left = max(area.Left, area.Right - new_w)
            self.Width = new_w

    def _restore_ui(self):
        try:
            w = float(self.cfg.get_option("names_win_w", 0) or 0)
            h = float(self.cfg.get_option("names_win_h", 0) or 0)
            if w >= self.MinWidth and h >= self.MinHeight:
                area = SystemParameters.WorkArea
                self.Width, self.Height = min(w, area.Width), min(h, area.Height)
            fit = self.cfg.get_option("names_autofit", True)
            self.c("chk_autofit").IsChecked = fit not in (False, "False", "false", 0, "0")
        except Exception:
            pass

    def _save_ui(self):
        try:
            self.cfg.names_win_w = int(self.ActualWidth)
            self.cfg.names_win_h = int(self.ActualHeight)
            self.cfg.names_autofit = bool(self.c("chk_autofit").IsChecked)
            script.save_config()
        except Exception:
            pass

    def _show_sheet_columns(self, on):
        vis, hid = Visibility.Visible, Visibility.Collapsed
        self.c("col_curno").Visibility = vis if on else hid
        self.c("col_newno").Visibility = vis if on else hid
        self.c("col_detail").Visibility = hid if on else vis

    def _fill_fields(self):
        self._busy = True
        cb = self.c("cb_field")
        cb.Items.Clear()
        for _, label in KINDS[max(self.c("cb_kind").SelectedIndex, 0)][2]:
            cb.Items.Add(label)
        cb.SelectedIndex = 0
        self._busy = False

    # ---------------------------------------------------------------- loading
    def load(self, uiapp):
        """Runs in API context."""
        uidoc = uiapp.ActiveUIDocument
        if uidoc is None:
            self.say(u"No active document.")
            return
        self.doc = uidoc.Document
        kind, field = self.kind(), self.field()
        self.progress(-1, 1)
        rows = collect(self.doc, kind, field)
        sel = selected_ids(uidoc, kind) if self.c("chk_selected").IsChecked else set()
        if kind == "sheets":
            rows.sort(key=lambda r: (r["group"].lower(), (r.get("number") or u"").lower()))
        else:
            rows.sort(key=lambda r: (r["group"].lower(), r["current"].lower()))

        self._busy = True
        self.table.BeginLoadData()
        self.table.Rows.Clear()
        self._scopes = {}
        for r in rows:
            scope = u"|".join(r["scope"]) if r["scope"] else u""
            row = self.table.NewRow()
            row["Sel"] = False
            row["Id"] = str(r["id"])
            row["Group"] = r["group"]
            row["Detail"] = r["detail"]
            row["Current"] = r["current"]
            row["New"] = r["current"]
            row["CurNo"] = r.get("number") or u""
            row["NewNo"] = r.get("number") or u""
            tpl_txt = r.get("tpl_name") or (NONE_TPL if "tpl_id" in r else u"")
            row["CurTpl"] = row["NewTpl"] = row["TplShow"] = tpl_txt
            row["DetailTip"] = r.get("tip") or r["detail"] or u""
            row["DetailNum"] = r.get("count") or 0
            row["Used"] = kind in USAGE_KINDS and (r.get("count") or 0) > 0
            row["CurTplId"] = row["NewTplId"] = str(r.get("tpl_id", -1))
            row["VType"] = r.get("vtype") or u""
            row["SwapId"] = u"-1"
            row["SwapShow"] = u""
            row["Status"] = u""
            row["State"] = u""
            row["Scope"] = scope
            row["InSel"] = r["id"] in sel
            self.table.Rows.Add(row)
        self.table.EndLoadData()
        self._busy = False
        self.validate()

        detail_headers = {"title": u"View name", "view_name": u"On sheet", "tpl_name": u"Used by",
                          "sheet_number": u"Sheet name",
                          "sheet_name": u"Sheet number", "families": u"Types",
                          "types": u"Family", "dimstyles": u"Used by"}
        self.c("col_detail").Header = detail_headers.get(field, detail_headers.get(kind, u"Detail"))
        self._show_sheet_columns(kind == "sheets")
        # "Used by" sorts by the number of views, not alphabetically
        self.c("col_detail").SortMemberPath = "DetailNum" if kind in USAGE_KINDS else "Detail"
        self.c("btn_del_unused").Visibility = (Visibility.Visible if kind in USAGE_KINDS
                                               else Visibility.Collapsed)
        if kind in USAGE_KINDS:
            self.c("btn_del_unused").Content = USAGE_KINDS[kind][0]
        if kind != "sheets":
            has_detail = any(r["detail"] for r in rows)
            self.c("col_detail").Visibility = Visibility.Visible if has_detail else Visibility.Collapsed
        self.c("col_swap").Visibility = (Visibility.Visible if kind == "dimstyles"
                                         else Visibility.Collapsed)
        show_tpl = kind == "views"
        self.c("col_tpl").Visibility = Visibility.Collapsed
        self.c("col_newtpl").Visibility = Visibility.Visible if show_tpl else Visibility.Collapsed
        self._templates = list_templates(self.doc) if show_tpl else []

        groups = sorted(set(r["group"] for r in rows), key=lambda g: g.lower())
        keep = self.c("cb_group").SelectedItem
        self._busy = True
        cb = self.c("cb_group")
        cb.Items.Clear()
        cb.Items.Add(ALL)
        for g in groups:
            cb.Items.Add(g)
        cb.SelectedItem = keep if keep in groups else ALL
        self._busy = False
        self.apply_filter()
        self.progress(0, 0)
        self.autofit()
        self.say(u"{} {} loaded.".format(len(rows), KINDS[self.c('cb_kind').SelectedIndex][1].lower()))

    # ---------------------------------------------------------------- filter
    def apply_filter(self):
        parts = []
        group = self.c("cb_group").SelectedItem
        if group and group != ALL:
            parts.append(u"Group = '{}'".format(group.replace(u"'", u"''")))
        text = (self.c("tb_search").Text or u"").strip()
        if text:
            pat = _like(text)
            parts.append(u"(Current LIKE '%{0}%' OR New LIKE '%{0}%' OR Detail LIKE '%{0}%'"
                         u" OR CurNo LIKE '%{0}%' OR NewNo LIKE '%{0}%'"
                         u" OR CurTpl LIKE '%{0}%' OR NewTpl LIKE '%{0}%')".format(pat))
        if self.c("chk_changed").IsChecked:
            parts.append(u"State <> ''")
        if self.c("chk_selected").IsChecked:
            parts.append(u"InSel = true")
        self.view.RowFilter = u" AND ".join(parts)
        self.update_counts()

    def visible_rows(self):
        return [drv.Row for drv in self.view]

    def target_rows(self):
        rows = self.visible_rows()
        checked = [r for r in rows if r["Sel"] == True]  # noqa: E712 (System.Boolean)
        return checked or rows

    def check_visible(self, value):
        self._busy = True
        for r in self.visible_rows():
            r["Sel"] = value
        self._busy = False

    # ---------------------------------------------------------------- validation
    def validate(self):
        """Mark every row: unchanged / will change / error (empty, bad characters,
        or a name that would be used twice in the same naming scope)."""
        sheets = self.kind() == "sheets"
        unique_col = "NewNo" if sheets else "New"

        def problem(new, what):
            stripped = new.strip()
            bad = bad_chars(new)
            if not stripped:
                return u"Empty " + what
            if bad:
                return u"Not allowed: " + bad
            if stripped != new:
                return u"Leading/trailing space"
            return None

        swapped_away = set(r["Id"] for r in self.table.Rows if (r["SwapId"] or u"-1") != u"-1")
        self._busy = True
        try:
            finals = {}
            for r in self.table.Rows:
                scope = r["Scope"]
                if scope:
                    key = (scope, r[unique_col])
                    finals[key] = finals.get(key, 0) + 1
            for r in self.table.Rows:
                new, cur = r["New"] or u"", r["Current"]
                state, status = u"", u""
                if sheets:
                    new_no, cur_no = r["NewNo"] or u"", r["CurNo"]
                    no_ch, name_ch = new_no != cur_no, new != cur
                    if no_ch or name_ch:
                        state = u"change"
                        status = (u"Number + name" if no_ch and name_ch
                                  else u"New number" if no_ch else u"New name")
                        err = (problem(new_no, u"number") if no_ch else None) or \
                              (problem(new, u"name") if name_ch else None)
                        if err:
                            state, status = u"error", err
                        elif no_ch and finals.get((r["Scope"], new_no), 0) > 1:
                            state, status = u"error", u"Number already used"
                else:
                    tpl_ch = (r["NewTplId"] or u"-1") != (r["CurTplId"] or u"-1")
                    if new != cur:
                        state = u"change"
                        status = u"Rename + template" if tpl_ch else u"Will rename"
                        err = problem(new, u"name")
                        if err:
                            state, status = u"error", err
                        elif r["Scope"] and finals.get((r["Scope"], new), 0) > 1:
                            state, status = u"error", u"Name already used"
                    elif tpl_ch:
                        state, status = u"change", u"New template"
                    swap = r["SwapId"] or u"-1"
                    if swap != u"-1" and state != u"error":
                        if swap in swapped_away:
                            state, status = u"error", u"Target is replaced too"
                        else:
                            state = u"change"
                            status = (status + u" + replace") if status else u"Replace dims"
                if not state and r["Id"] in self._applied and \
                        self._applied[r["Id"]] == (r["CurNo"], r["Current"], r["CurTplId"]):
                    state, status = u"done", u"Done"
                if r["State"] != state:
                    r["State"] = state
                if r["Status"] != status:
                    r["Status"] = status
        finally:
            self._busy = False
        self.update_counts()

    def update_counts(self):
        n_vis = self.view.Count
        n_change = sum(1 for r in self.table.Rows if r["State"] == u"change")
        n_err = sum(1 for r in self.table.Rows if r["State"] == u"error")
        text = u"{} row(s) shown · {} to rename".format(n_vis, n_change)
        if n_err:
            text += u" · {} with errors (not applied)".format(n_err)
        self.say(text)

    # ---------------------------------------------------------------- events
    def on_column_changed(self, sender, e):
        if self._busy or e.Column.ColumnName not in ("New", "NewNo"):
            return
        self.validate()

    def on_kind_changed(self, sender, e):
        if self._busy:
            return
        if self._pending_changes() and not forms.alert(
                u"Discard the staged names that are not applied yet?", yes=True, no=True,
                title=TITLE):
            self._busy = True
            self.c("cb_kind").SelectedIndex = self._kind_index
            self._busy = False
            return
        self._kind_index = self.c("cb_kind").SelectedIndex
        self._applied = {}
        self._fill_fields()
        self.post(self.load, u"Loading...")

    def on_field_changed(self, sender, e):
        if self._busy:
            return
        if self.kind() == "sheets":
            self.say(u"Rules now work on the sheet {}.".format(
                u"number" if self.field() == "sheet_number" else u"name"))
            return
        self.post(self.load, u"Loading...")

    def on_filter_changed(self, sender, e):
        if self._busy:
            return
        self.apply_filter()

    def on_refresh(self, sender, e):
        self.post(self.load, u"Loading...")

    def _pending_changes(self):
        return any(r["State"] for r in self.table.Rows)

    def on_preview(self, sender, e):
        find = self.c("tb_find").Text or u""
        repl = self.c("tb_repl").Text or u""
        prefix = self.c("tb_prefix").Text or u""
        suffix = self.c("tb_suffix").Text or u""
        case = self.c("cb_case").SelectedItem or u"Keep case"
        match_case = bool(self.c("chk_case").IsChecked)
        if not (find or prefix or suffix or case != u"Keep case"):
            self.say(u"Type a Find text, a prefix, a suffix or pick a letter case first.")
            return
        # Each preview starts from the current names: rules from an earlier preview
        # are dropped and only the rules typed now are applied.
        self._busy = True
        try:
            for r in self.table.Rows:
                r["New"] = r["Current"]
                r["NewNo"] = r["CurNo"]
            on_no = self.kind() == "sheets" and self.field() == "sheet_number"
            src, dst = ("CurNo", "NewNo") if on_no else ("Current", "New")
            rows = self.target_rows()
            total = len(rows)
            for i, r in enumerate(rows):
                r[dst] = apply_rules(r[src] or u"", find, repl, match_case, prefix, suffix, case)
                if i % 200 == 0:
                    self.progress(i, total)
        finally:
            self._busy = False
        self.progress(total, total)
        self.validate()
        self.apply_filter()
        self.progress(0, 0)

    def on_reset(self, sender, e):
        for name in ("tb_find", "tb_repl", "tb_prefix", "tb_suffix"):
            self.c(name).Text = u""
        self.c("cb_case").SelectedIndex = 0
        self._busy = True
        try:
            for r in self.table.Rows:
                r["New"] = r["Current"]
                r["NewNo"] = r["CurNo"]
                r["NewTpl"] = r["CurTpl"]
                r["NewTplId"] = r["CurTplId"]
                r["TplShow"] = r["CurTpl"]
                r["SwapId"] = u"-1"
                r["SwapShow"] = u""
        finally:
            self._busy = False
        self.validate()
        self.apply_filter()

    def on_apply(self, sender, e):
        try:
            self.c("grid").CommitEdit()
        except Exception:
            pass
        kind, field = self.kind(), self.field()
        if kind == "sheets":
            changes = [(int(r["Id"]), r["CurNo"], r["NewNo"], r["Current"], r["New"])
                       for r in self.table.Rows if r["State"] == u"change"]
        else:
            changes = [(int(r["Id"]), r["Current"], r["New"]) for r in self.table.Rows
                       if r["State"] == u"change" and r["New"] != r["Current"]]
        tpl_changes = []
        if kind == "views":
            tpl_changes = [(int(r["Id"]), r["New"], int(r["NewTplId"] or -1)) for r in self.table.Rows
                           if r["State"] == u"change" and r["NewTplId"] != r["CurTplId"]]
        swaps, swap_names, n_swap_dims = {}, {}, 0
        if kind == "dimstyles":
            for r in self.table.Rows:
                if r["State"] == u"change" and (r["SwapId"] or u"-1") != u"-1":
                    swaps[int(r["Id"])] = int(r["SwapId"])
                    swap_names[int(r["Id"])] = r["Current"]
                    n_swap_dims += int(r["DetailNum"] or 0)
        n_err = sum(1 for r in self.table.Rows if r["State"] == u"error")
        if not changes and not tpl_changes and not swaps:
            self.say(u"Nothing to change." + (u" Fix the rows marked in red first." if n_err else u""))
            return
        parts = []
        if changes:
            parts.append(u"rename {} item(s)".format(len(changes)))
        if tpl_changes:
            parts.append(u"change the view template of {} view(s)".format(len(tpl_changes)))
        if swaps:
            parts.append(u"move about {} dimension(s) from {} style(s) to their new style".format(
                n_swap_dims, len(swaps)))
        msg = u"{} in the model?".format(u" and ".join(parts)).capitalize()
        if n_err:
            msg += u"\n{} row(s) with errors are skipped.".format(n_err)
        msg += u"\nOne Ctrl+Z in Revit undoes all of it."
        if not forms.alert(msg, yes=True, no=True, title=TITLE):
            return
        expected = {}
        for r in self.table.Rows:
            if r["State"] != u"change":
                continue
            expected[r["Id"]] = (r["NewNo"] if kind == "sheets" else r["CurNo"], r["New"], r["NewTplId"])

        def job(uiapp):
            self._applied = expected
            self.progress(0, len(changes))
            doc = uiapp.ActiveUIDocument.Document
            group = TransactionGroup(doc, u"Vsgn-Utility - Name Manager")
            group.Start()
            try:
                done, failures = 0, []
                if kind == "sheets":
                    done, failures = apply_sheet_renames(doc, changes, progress=self.progress)
                elif changes:
                    done, failures = apply_renames(doc, kind, field, changes, progress=self.progress)
                n_tpl = 0
                if tpl_changes:
                    n_tpl, f2 = apply_templates(doc, tpl_changes)
                    failures += f2
                n_dims = 0
                if swaps:
                    n_dims, f3 = apply_dim_swaps(doc, swaps, swap_names)
                    failures += f3
                group.Assimilate()
            except Exception:
                if group.HasStarted() and not group.HasEnded():
                    group.RollBack()
                raise
            self.load(uiapp)
            text = u"Renamed {} item(s).".format(done)
            if tpl_changes:
                text += u" Template set on {} view(s).".format(n_tpl)
            if swaps:
                text += (u" {} dimension(s) moved to the new style; the old styles are now"
                         u" unused (Delete unused dim styles removes them).".format(n_dims))
            if failures:
                text += u" {} failed.".format(len(failures))
                lines = [u"{} -> {}: {}".format(o, n, ex) for o, n, ex in failures[:15]]
                forms.alert(u"Some names could not be applied:\n\n" + u"\n".join(lines),
                            title=TITLE)
            self.say(text)
        self.post(job, u"Renaming...")

    def on_cell_edit_ending(self, sender, e):
        def later():
            try:
                self.c("grid").CommitEdit(DataGridEditingUnit.Row, True)
            except Exception:
                pass
            self.validate()
        self.Dispatcher.BeginInvoke(Action(later), DispatcherPriority.Background)

    def on_double_click(self, sender, e):
        """Double-click on an editable cell starts typing in it right away;
        on any other cell it opens the view / sheet or selects the family."""
        grid = self.c("grid")
        cell, node = None, e.OriginalSource
        while node is not None and not isinstance(node, DataGridCell):
            try:
                node = VisualTreeHelper.GetParent(node)
            except Exception:
                node = None
        cell = node
        if cell is None:
            return
        if cell.Column is self.c("col_swap"):
            e.Handled = True
            self.pick_swap(cell.DataContext.Row)
            return
        if cell.Column is self.c("col_newtpl") or cell.Column is self.c("col_tpl"):
            e.Handled = True
            self.pick_template(cell.DataContext.Row)
            return
        if not cell.Column.IsReadOnly:
            if not cell.IsEditing:
                grid.SelectedItem = cell.DataContext
                grid.CurrentCell = DataGridCellInfo(cell.DataContext, cell.Column)
                grid.BeginEdit()
                e.Handled = True
            return
        item = cell.DataContext
        try:
            row = item.Row
        except Exception:
            return
        kind, eid = self.kind(), int(row["Id"])

        def job(uiapp):
            self.say(open_or_select(uiapp.ActiveUIDocument, kind, eid))
        self.post(job, u"Opening...")

    # ---------------------------------------------------------------- multi-tick
    def _ancestor(self, node, cls):
        while node is not None and not isinstance(node, cls):
            try:
                node = VisualTreeHelper.GetParent(node)
            except Exception:
                return None
        return node

    def on_grid_mouse_down(self, sender, e):
        """Remember the selection before the click on a checkbox can change it."""
        if self._ancestor(e.OriginalSource, CheckBox) is not None:
            self._sel_snapshot = list(self.c("grid").SelectedItems)
        else:
            self._sel_snapshot = []

    def _tick_rows(self, items, value):
        self._busy = True
        try:
            for item in items:
                try:
                    item.Row["Sel"] = value
                except Exception:
                    pass
        finally:
            self._busy = False

    def on_grid_click(self, sender, e):
        box = e.OriginalSource
        if not isinstance(box, CheckBox):
            return
        item = box.DataContext
        snap = self._sel_snapshot
        self._sel_snapshot = []
        if len(snap) < 2 or item not in snap:
            return
        self._tick_rows(snap, bool(box.IsChecked))
        grid = self.c("grid")
        try:
            grid.SelectedItems.Clear()
            for it in snap:
                grid.SelectedItems.Add(it)
        except Exception:
            pass

    def on_grid_key(self, sender, e):
        """Space ticks / unticks every selected row (when not typing in a cell)."""
        if e.Key != Key.Space:
            return
        grid = self.c("grid")
        cell = self._ancestor(e.OriginalSource, DataGridCell)
        if cell is not None and cell.IsEditing:
            return
        items = list(grid.SelectedItems)
        if not items:
            return
        try:
            value = not all(it.Row["Sel"] == True for it in items)   # noqa: E712
        except Exception:
            return
        self._tick_rows(items, value)
        e.Handled = True

    def on_delete_unused(self, sender, e):
        kind = self.kind()
        if kind not in USAGE_KINDS:
            return
        label = USAGE_KINDS[kind][1]
        rows = [r for r in self.target_rows() if r["Used"] != True]   # noqa: E712
        if not rows:
            self.say(u"Nothing unused among the rows shown / checked.")
            return
        names = sorted((r["Current"] for r in rows), key=lambda n: n.lower())
        listing = u"\n".join(names[:25]) + (u"\n... and {} more".format(len(names) - 25)
                                             if len(names) > 25 else u"")
        if not forms.alert(u"Delete {} unused {}?\n\n{}\n\n"
                           u"One Ctrl+Z in Revit brings them back.".format(len(rows), label, listing),
                           yes=True, no=True, title=TITLE):
            return
        ids = [int(r["Id"]) for r in rows]

        def job(uiapp):
            doc = uiapp.ActiveUIDocument.Document
            done, failed = 0, []
            t = Transaction(doc, u"Vsgn-Utility - Delete unused {}".format(label))
            t.Start()
            try:
                for i in ids:
                    name = i
                    try:
                        e = doc.GetElement(_eid(i))
                        if e is None:
                            continue
                        name = _ename(e) or i
                        st = SubTransaction(doc)
                        st.Start()
                        try:
                            doc.Delete(e.Id)
                            st.Commit()
                            done += 1
                        except Exception:
                            st.RollBack()
                            raise
                    except Exception as ex:
                        failed.append(u"{}: {}".format(name, ex))
                t.Commit()
            except Exception:
                if t.HasStarted() and not t.HasEnded():
                    t.RollBack()
                raise
            self.load(uiapp)
            if failed:
                forms.alert(u"Some items could not be deleted (Revit keeps at least one style of "
                            u"each kind):\n\n" + u"\n".join(failed[:15]), title=TITLE)
            self.say(u"Deleted {} unused {}.".format(done, label))
        self.post(job, u"Deleting...")

    def on_tpl_changed(self, sender, e):
        if not self._busy and e.Column.ColumnName == "NewTplId":
            self.validate()

    def pick_swap(self, row):
        """Pick the style that takes over all dimensions of this one (same kind:
        linear -> linear, spot elevation -> spot elevation ...). With the row
        checked, every checked style of the same kind gets the same target."""
        group = row["VType"]
        targets = [row]
        if row["Sel"] == True:   # noqa: E712
            targets = [r for r in self.table.Rows if r["Sel"] == True and r["VType"] == group]  # noqa: E712
        away = set(r["Id"] for r in targets)
        names = {}
        for r in self.table.Rows:
            if r["VType"] == group and r["Id"] not in away:
                label = r["Current"]
                if label in names:
                    label = u"{} [{}]".format(label, r["Id"])
                names[label] = r["Id"]
        if not names:
            self.say(u"No other {} style to move these dimensions to.".format(group.lower()))
            return
        keep = u"<Keep this style>"
        picked = forms.SelectFromList.show(
            [keep] + sorted(names.keys(), key=lambda n: n.lower()),
            title=u"Move the dimensions of '{}' to:".format(row["Current"]) if len(targets) == 1
            else u"Move the dimensions of {} checked {} styles to:".format(len(targets), group),
            button_name=u"Use this style", multiselect=False, width=520, height=600)
        if not picked:
            return
        self._busy = True
        try:
            for r in targets:
                if picked == keep:
                    r["SwapId"], r["SwapShow"] = u"-1", u""
                else:
                    r["SwapId"] = names[picked]
                    r["SwapShow"] = u"\u2192  " + picked
        finally:
            self._busy = False
        self.validate()
        self.apply_filter()

    def pick_template(self, row):
        """Searchable list of the templates that fit this view's type. When the
        row is checked, the choice goes to every checked view of the same type."""
        vtype = row["VType"]
        fits = [t for t in self._templates if t[2] == vtype] or list(self._templates)
        names = {}
        for tid, name, vt in fits:
            label = name if name not in names else u"{} ({})".format(name, _pretty(vt))
            names[label] = tid
        options = [NONE_TPL] + sorted(names.keys(), key=lambda n: n.lower())
        picked = forms.SelectFromList.show(
            options, title=u"View template for: {}".format(row["Current"]),
            button_name=u"Use this template", multiselect=False, width=520, height=600)
        if not picked:
            return
        tid = -1 if picked == NONE_TPL else names[picked]
        label = NONE_TPL if tid < 0 else dict((t[0], t[1]) for t in fits).get(tid, picked)
        targets = [row]
        if row["Sel"] == True:   # noqa: E712
            targets = [r for r in self.table.Rows if r["Sel"] == True and r["VType"] == vtype]  # noqa: E712
        self._busy = True
        try:
            for r in targets:
                r["NewTpl"] = label
                r["NewTplId"] = str(tid)
                r["TplShow"] = (r["CurTpl"] if str(tid) == r["CurTplId"]
                                else u"{}  \u2192  {}".format(r["CurTpl"], label))
        finally:
            self._busy = False
        self.validate()
        self.apply_filter()
        if len(targets) > 1:
            self.say(u"Template staged on {} checked view(s). ".format(len(targets)) + self.c("status").Text)

    def on_closed(self, sender, e):
        global _WINDOW
        self._save_ui()
        _WINDOW = None


def run():
    global _WINDOW
    doc = revit.doc
    if doc is None or doc.IsFamilyDocument:
        forms.alert("Open a project first.", title=TITLE)
        return
    if _WINDOW is not None:
        try:
            _WINDOW.Activate()
            return
        except Exception:
            _WINDOW = None
    handler = _JobHandler()
    event = ExternalEvent.Create(handler)   # must be created in API context
    _WINDOW = NameManager(HOST_APP.uiapp, handler, event)
    _WINDOW.show(modal=False)
