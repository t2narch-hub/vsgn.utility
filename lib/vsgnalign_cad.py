# -*- coding: utf-8 -*-
"""
vsgnalign_cad.py - CAD Manager of the Vsgn-Utility extension.
Author: Tu Thanh Nhan

Lists every CAD file (DWG, DGN, DXF, SAT, SKP ...) in the project, in one
modeless window:
    Link        a linked CAD placed in the model or in one view
    Import      an imported CAD (the file is embedded in the project)
    Not placed  a CAD link / import type with no instance left
    In family   CAD geometry inside a loadable family
                - found from the geometry of a placed instance (fast)
                - "Deep scan families" opens every other family to look inside

Double-click: a view-specific CAD opens its view and is selected; a model CAD
is shown in a view Revit picks; a family is shown by selecting its instances.
Delete removes the checked CAD instances (and their type once no instance is
left), in one transaction.

Every action that reads or changes the model runs through an ExternalEvent.
Compatible with Revit 2017 - 2026 (IronPython 2.7 and CPython 3 engines).
"""

import clr
import System

try:
    clr.AddReference("System.Data")
except Exception:
    pass

from Autodesk.Revit.DB import (
    FilteredElementCollector, ImportInstance, CADLinkType, Family, FamilyInstance,
    FamilySymbol, GeometryInstance, GraphicsStyle, BuiltInCategory, Options, ViewDetailLevel,
    Transaction, ElementId, View,
)
from Autodesk.Revit.UI import IExternalEventHandler, ExternalEvent

from pyrevit import HOST_APP, revit, forms, script

from System import String, Boolean, Action, Int32
from System.Collections.Generic import List
from System.Data import DataTable
from System.Windows import Visibility, RoutedEventHandler
from System.Windows.Controls import CheckBox, DataGridCell
from System.Windows.Controls.Primitives import ButtonBase
from System.Windows.Input import Key
from System.Windows.Media import VisualTreeHelper
from System.Windows.Threading import DispatcherPriority

try:
    unicode
except NameError:            # CPython engine
    unicode = str

__author__ = "Tu Thanh Nhan"

TITLE = "Vsgn-Utility - CAD Manager"
ALL = u"(All)"
KINDS = (u"Link", u"Import", u"Not placed", u"In family")

_WINDOW = None


# --------------------------------------------------------------------------
# Helpers (API context only)
# --------------------------------------------------------------------------
def _id_int(eid):
    try:
        return eid.Value
    except AttributeError:
        return eid.IntegerValue


def _eid(value):
    try:
        return ElementId(System.Int64(value))
    except Exception:
        return ElementId(int(value))


def _name(e):
    """Element name; ElementType.Name can fail in some engines, so fall back
    to the Element.Name property getter."""
    try:
        return e.Name or u""
    except Exception:
        pass
    from Autodesk.Revit.DB import Element
    for get in (lambda: Element.Name.GetValue(e), lambda: Element.Name.__get__(e)):
        try:
            return get() or u""
        except Exception:
            pass
    return u""


def _link_status(cad_type):
    """Loaded / Not found / Unloaded ... for a linked CAD type."""
    try:
        ref = cad_type.GetExternalFileReference()
        status = str(ref.GetLinkedFileStatus())
        return {"Loaded": u"Loaded", "NotFound": u"Not found", "Unloaded": u"Unloaded",
                "LocallyUnloaded": u"Unloaded", "Invalid": u"Invalid"}.get(status, status)
    except Exception:
        return u""


def _link_path(cad_type):
    try:
        from Autodesk.Revit.DB import ModelPathUtils
        ref = cad_type.GetExternalFileReference()
        return ModelPathUtils.ConvertModelPathToUserVisiblePath(ref.GetAbsolutePath())
    except Exception:
        return u""


def _import_style_names(geo, parent_id, out, depth=0):
    """Collect the names of CAD files found in a geometry element: imported
    geometry carries a GraphicsStyle whose category sits under
    'Imports in Families' (subcategory = file name)."""
    if geo is None or depth > 6:
        return
    for g in geo:
        try:
            if isinstance(g, GeometryInstance):
                _import_style_names(g.GetSymbolGeometry(), parent_id, out, depth + 1)
                continue
            sid = g.GraphicsStyleId
            if sid is None or sid == ElementId.InvalidElementId:
                continue
            key = _id_int(sid)
            if key in out["seen"]:
                name = out["seen"][key]
            else:
                name = None
                gs = out["doc"].GetElement(sid)
                cat = gs.GraphicsStyleCategory if isinstance(gs, GraphicsStyle) else None
                while cat is not None:
                    par = cat.Parent
                    if par is not None and _id_int(par.Id) == parent_id:
                        name = cat.Name
                        break
                    cat = par
                out["seen"][key] = name
            if name:
                out["names"].add(name)
        except Exception:
            pass


def collect(doc, progress=None):
    """Rows: dicts with id, kind, file, status, place, where, path, target, sel."""
    rows = []
    type_used = {}

    # 1. CAD instances (links and imports)
    for inst in FilteredElementCollector(doc).OfClass(ImportInstance):
        try:
            ctype = doc.GetElement(inst.GetTypeId())
        except Exception:
            ctype = None
        fname = _name(ctype) if ctype is not None else _name(inst)
        linked = bool(getattr(inst, "IsLinked", False))
        if ctype is not None:
            type_used[_id_int(ctype.Id)] = type_used.get(_id_int(ctype.Id), 0) + 1
        place, where, view_id = u"Model", u"", -1
        if inst.ViewSpecific:
            place = u"View-specific"
            v = doc.GetElement(inst.OwnerViewId)
            where = _name(v) if v is not None else u""
            view_id = _id_int(inst.OwnerViewId)
        else:
            try:
                lvl = doc.GetElement(inst.LevelId)
                if lvl is not None:
                    where = u"Level: " + _name(lvl)
            except Exception:
                pass
        rows.append(dict(
            id=_id_int(inst.Id), kind=u"Link" if linked else u"Import", file=fname,
            status=_link_status(ctype) if (linked and ctype is not None) else u"Embedded",
            place=place, where=where, view=view_id,
            path=_link_path(ctype) if (linked and ctype is not None) else u"",
            type_id=_id_int(ctype.Id) if ctype is not None else -1,
            pinned=bool(getattr(inst, "Pinned", False))))

    # 2. CAD types with no instance left
    for ctype in FilteredElementCollector(doc).OfClass(CADLinkType):
        if _id_int(ctype.Id) in type_used:
            continue
        linked = False
        try:
            linked = bool(ctype.IsExternalFileReference())
        except Exception:
            pass
        rows.append(dict(
            id=_id_int(ctype.Id), kind=u"Not placed", file=_name(ctype),
            status=_link_status(ctype) if linked else u"Embedded",
            place=u"Link type" if linked else u"Import type", where=u"", view=-1,
            path=_link_path(ctype) if linked else u"", type_id=_id_int(ctype.Id), pinned=False))

    return rows


def _imports_parent_id(doc):
    try:
        from Autodesk.Revit.DB import Category
        cat = Category.GetCategory(doc, BuiltInCategory.OST_ImportObjectStyles)
        return _id_int(cat.Id) if cat is not None else None
    except Exception:
        return None


def _import_subcategory_names(doc):
    """Names under 'Imports in Families' in Object Styles. Empty = no family in
    the project carries CAD, so the family scan can be skipped entirely."""
    try:
        from Autodesk.Revit.DB import Category
        cat = Category.GetCategory(doc, BuiltInCategory.OST_ImportObjectStyles)
        if cat is None:
            return []
        return [c.Name for c in cat.SubCategories]
    except Exception:
        return []


def _family_fingerprint(doc):
    """Changes when families are loaded, reloaded or removed (cheap)."""
    n, top = 0, 0
    for fam in FilteredElementCollector(doc).OfClass(Family):
        n += 1
        top = max(top, _id_int(fam.Id))
    return (n, top, len(_import_subcategory_names(doc)))


def scan_placed_families(doc, progress=None):
    """CAD inside families, read from ONE placed instance of each family."""
    parent_id = _imports_parent_id(doc)
    if parent_id is None or not _import_subcategory_names(doc):
        return []
    # symbol id -> family id, from the (short) list of types
    sym_fam = {}
    for sym in FilteredElementCollector(doc).OfClass(FamilySymbol):
        try:
            sym_fam[_id_int(sym.Id)] = _id_int(sym.Family.Id)
        except Exception:
            pass
    first, counts = {}, {}
    for fi in FilteredElementCollector(doc).OfClass(FamilyInstance).WhereElementIsNotElementType():
        fid = sym_fam.get(_id_int(fi.GetTypeId()))
        if fid is None:
            continue
        counts[fid] = counts.get(fid, 0) + 1
        if fid not in first:
            first[fid] = fi
    out = {"doc": doc, "seen": {}, "names": set()}
    rows = []
    total = len(first)
    opt3d = Options()
    for i, (fid, fi) in enumerate(first.items()):
        if progress is not None and i % 25 == 0:
            progress(i, total)
        out["names"] = set()
        try:
            if fi.ViewSpecific:
                opt = Options()
                opt.View = doc.GetElement(fi.OwnerViewId)
            else:
                opt = opt3d
            _import_style_names(fi.get_Geometry(opt), parent_id, out)
        except Exception:
            continue
        if out["names"]:
            fam = doc.GetElement(_eid(fid))
            if fam is not None:
                rows.append(_family_row(fam, sorted(out["names"]), counts.get(fid, 0)))
    return rows


# Family scan results kept while Revit is open: {document key: (fingerprint, rows, time)}
_FAMILY_CACHE = {}


def _doc_key(doc):
    try:
        return doc.PathName or doc.Title
    except Exception:
        return str(doc.GetHashCode())


def _family_row(fam, names, n_placed):
    cat = u""
    try:
        cat = fam.FamilyCategory.Name if fam.FamilyCategory is not None else u""
    except Exception:
        pass
    return dict(
        id=_id_int(fam.Id), kind=u"In family", file=u", ".join(names),
        status=u"Embedded", place=u"Placed {}x".format(n_placed) if n_placed else u"Not placed",
        where=u"{}{}".format(fam.Name, u"  [{}]".format(cat) if cat else u""), view=-1,
        path=u"", type_id=-1, pinned=False)


def deep_scan_families(doc, skip_ids, progress=None):
    """Open every editable loadable family not in skip_ids and look for
    ImportInstance elements inside. Slow: one family document at a time."""
    rows = []
    counts = {}
    for fi in FilteredElementCollector(doc).OfClass(FamilyInstance):
        try:
            fid = _id_int(fi.Symbol.Family.Id)
            counts[fid] = counts.get(fid, 0) + 1
        except Exception:
            pass
    fams = []
    for fam in FilteredElementCollector(doc).OfClass(Family):
        try:
            if fam.IsInPlace or not fam.IsEditable or _id_int(fam.Id) in skip_ids:
                continue
        except Exception:
            continue
        fams.append(fam)
    total = len(fams)
    for i, fam in enumerate(fams):
        if progress is not None:
            progress(i, total)
        fdoc = None
        try:
            fdoc = doc.EditFamily(fam)
            names = set()
            for inst in FilteredElementCollector(fdoc).OfClass(ImportInstance):
                try:
                    t = fdoc.GetElement(inst.GetTypeId())
                    names.add(_name(t) if t is not None else _name(inst))
                except Exception:
                    names.add(u"(CAD)")
            if names:
                rows.append(_family_row(fam, sorted(names), counts.get(_id_int(fam.Id), 0)))
        except Exception:
            pass
        finally:
            if fdoc is not None:
                try:
                    fdoc.Close(False)
                except Exception:
                    pass
    return rows, total


def show_row(uidoc, kind, eid, view_id):
    doc = uidoc.Document
    e = doc.GetElement(_eid(eid))
    if e is None:
        return u"Element no longer exists - press Refresh."
    if kind == u"Not placed":
        return u"This CAD type has no instance to show."
    ids = List[ElementId]()
    if kind == u"In family":
        sym_ids = set(_id_int(i) for i in e.GetFamilySymbolIds())
        for fi in FilteredElementCollector(doc).OfClass(FamilyInstance):
            try:
                if _id_int(fi.Symbol.Id) in sym_ids:
                    ids.Add(fi.Id)
            except Exception:
                pass
        if not ids.Count:
            return u"The family is loaded but not placed."
    else:
        ids.Add(e.Id)
        if view_id >= 0:
            v = doc.GetElement(_eid(view_id))
            if isinstance(v, View):
                uidoc.ActiveView = v
    uidoc.Selection.SetElementIds(ids)
    try:
        uidoc.ShowElements(ids)
    except Exception:
        return u"Selected, but Revit found no open view that shows it."
    return u"Showing {} element(s).".format(ids.Count)


def delete_rows(doc, items):
    """items: list of (kind, id, type_id). Returns (instances deleted, types deleted, failures)."""
    n_inst, n_type, failures = 0, 0, []
    type_ids = set()
    t = Transaction(doc, u"Vsgn-Utility - Delete CAD")
    t.Start()
    try:
        for kind, eid, tid in items:
            label = eid
            try:
                e = doc.GetElement(_eid(eid))
                if e is None:
                    continue
                label = _name(e)
                if kind == u"Not placed":
                    doc.Delete(e.Id)
                    n_type += 1
                else:
                    doc.Delete(e.Id)
                    n_inst += 1
                    if tid >= 0:
                        type_ids.add(tid)
            except Exception as ex:
                failures.append(u"{}: {}".format(label, ex))
        # a CAD type with no instance left goes too (it would stay in Manage Links)
        left = set()
        for inst in FilteredElementCollector(doc).OfClass(ImportInstance):
            try:
                left.add(_id_int(inst.GetTypeId()))
            except Exception:
                pass
        for tid in type_ids - left:
            try:
                doc.Delete(_eid(tid))
                n_type += 1
            except Exception:
                pass
        t.Commit()
    except Exception:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        raise
    return n_inst, n_type, failures


class _JobHandler(IExternalEventHandler):
    __namespace__ = "VsgnAlignCad"   # required by pythonnet 3 (CPython engine)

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
        return "Vsgn-Utility CAD Manager"


# --------------------------------------------------------------------------
# Window
# --------------------------------------------------------------------------
XAML = u"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Vsgn-Utility - CAD Manager" Width="1100" Height="640"
        MinWidth="760" MinHeight="420" WindowStartupLocation="CenterScreen"
        ShowInTaskbar="False" FontSize="12" ResizeMode="CanResizeWithGrip">
  <Window.Resources>
    <Style TargetType="Button">
      <Setter Property="Margin" Value="3"/>
      <Setter Property="Padding" Value="10,3"/>
      <Setter Property="Height" Value="26"/>
    </Style>
    <Style TargetType="TextBox">
      <Setter Property="Margin" Value="3"/>
      <Setter Property="Height" Value="26"/>
      <Setter Property="VerticalContentAlignment" Value="Center"/>
    </Style>
    <Style TargetType="ComboBox">
      <Setter Property="Margin" Value="3"/>
      <Setter Property="Height" Value="26"/>
      <Setter Property="VerticalContentAlignment" Value="Center"/>
    </Style>
    <Style TargetType="CheckBox">
      <Setter Property="Margin" Value="6,3"/>
      <Setter Property="VerticalAlignment" Value="Center"/>
    </Style>
    <Style TargetType="TextBlock">
      <Setter Property="VerticalAlignment" Value="Center"/>
    </Style>
  </Window.Resources>
  <Grid Margin="10">
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>
    <Grid Grid.Row="0">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="Auto"/><ColumnDefinition Width="150"/>
        <ColumnDefinition Width="Auto"/><ColumnDefinition Width="*"/>
        <ColumnDefinition Width="Auto"/>
      </Grid.ColumnDefinitions>
      <TextBlock Grid.Column="0" Text="Show:"/>
      <ComboBox Grid.Column="1" x:Name="cb_kind"/>
      <TextBlock Grid.Column="2" Text="  Search:"/>
      <TextBox Grid.Column="3" x:Name="tb_search"/>
      <Button Grid.Column="4" x:Name="btn_refresh" Content="Refresh"/>
    </Grid>
    <StackPanel Grid.Row="1" Orientation="Horizontal" Margin="0,2,0,4">
      <Button x:Name="btn_check_all" Content="Check all"/>
      <Button x:Name="btn_check_none" Content="Uncheck all"/>
      <Button x:Name="btn_rescan" Content="Rescan families" Margin="14,3,3,3"
              ToolTip="Look again for CAD inside the placed families (results are kept while Revit is open)"/>
      <Button x:Name="btn_deep" Content="Deep scan families..."
              ToolTip="Open every family that is not placed (or showed no CAD) and look for CAD inside. Can take a few minutes."/>
      <TextBlock x:Name="legend" Margin="14,0,0,0" Foreground="#666666"
                 Text="Orange = imported CAD   ·   Red = link not found   ·   Grey = no instance left"/>
    </StackPanel>
    <DataGrid Grid.Row="2" x:Name="grid" AutoGenerateColumns="False" CanUserAddRows="False"
              CanUserDeleteRows="False" SelectionMode="Extended" HeadersVisibility="Column"
              GridLinesVisibility="Horizontal" HorizontalGridLinesBrush="#E6E6E6" IsReadOnly="False">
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
            <DataTrigger Binding="{Binding Kind}" Value="Import">
              <Setter Property="Background" Value="#FDEBD7"/>
            </DataTrigger>
            <DataTrigger Binding="{Binding Kind}" Value="Not placed">
              <Setter Property="Foreground" Value="#7A7A7A"/>
            </DataTrigger>
            <DataTrigger Binding="{Binding Status}" Value="Not found">
              <Setter Property="Background" Value="#FBE0DD"/>
            </DataTrigger>
            <Trigger Property="IsSelected" Value="True">
              <Setter Property="Background" Value="#DCEBFA"/>
            </Trigger>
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
        <DataGridTextColumn Header="Kind" Width="80" IsReadOnly="True" Binding="{Binding Kind}"/>
        <DataGridTextColumn Header="CAD file" Width="2*" IsReadOnly="True" Binding="{Binding File}">
          <DataGridTextColumn.ElementStyle>
            <Style TargetType="TextBlock">
              <Setter Property="ToolTip" Value="{Binding Path}"/>
            </Style>
          </DataGridTextColumn.ElementStyle>
        </DataGridTextColumn>
        <DataGridTextColumn Header="Status" Width="80" IsReadOnly="True" Binding="{Binding Status}"/>
        <DataGridTextColumn Header="Placement" Width="100" IsReadOnly="True" Binding="{Binding Place}"/>
        <DataGridTextColumn Header="View / Family (double-click to show)" Width="2*" IsReadOnly="True" Binding="{Binding Where}"/>
        <DataGridTextColumn Header="Pinned" Width="55" IsReadOnly="True" Binding="{Binding PinText}"/>
      </DataGrid.Columns>
    </DataGrid>
    <DockPanel Grid.Row="3" Margin="0,6,0,0">
      <Button x:Name="btn_delete" DockPanel.Dock="Right" Content="Delete checked..." FontWeight="Bold"
              Foreground="#B3261E" Padding="16,3"/>
      <ProgressBar x:Name="pbar" DockPanel.Dock="Left" Width="180" Height="14" Margin="3,0,10,0"
                   VerticalAlignment="Center" Minimum="0" Maximum="100" Value="0"/>
      <TextBlock x:Name="status" Margin="3" Foreground="#555555" TextWrapping="Wrap"/>
    </DockPanel>
  </Grid>
</Window>
"""


class CadManager(forms.WPFWindow):
    def __init__(self, uiapp, handler, event):
        forms.WPFWindow.__init__(self, XAML, literal_string=True)
        self.handler, self.event = handler, event
        self.handler.on_error = lambda ex: self.say(u"Error: {}".format(ex))
        self._busy = False
        self._sel_snapshot = []

        self.table = DataTable("cad")
        for col, typ in (("Sel", Boolean), ("Id", String), ("Kind", String), ("File", String),
                         ("Status", String), ("Place", String), ("Where", String),
                         ("Path", String), ("View", String), ("TypeId", String),
                         ("PinText", String)):
            self.table.Columns.Add(col, clr.GetClrType(typ))
        self.view = self.table.DefaultView
        self.c("grid").ItemsSource = self.view

        cb = self.c("cb_kind")
        cb.Items.Add(ALL)
        for k in KINDS:
            cb.Items.Add(k)
        cb.SelectedIndex = 0

        cb.SelectionChanged += self.on_filter
        self.c("tb_search").TextChanged += self.on_filter
        self.c("btn_refresh").Click += lambda s, e: self.post(self.load, u"Loading...")
        self.c("btn_check_all").Click += lambda s, e: self.tick_visible(True)
        self.c("btn_check_none").Click += lambda s, e: self.tick_visible(False)
        self.c("btn_deep").Click += self.on_deep_scan
        self.c("btn_rescan").Click += lambda s, e: self.post(
            lambda uiapp: self.scan_families(uiapp, force=True), u"Scanning families...")
        self.c("btn_delete").Click += self.on_delete
        grid = self.c("grid")
        grid.PreviewMouseDoubleClick += self.on_double_click
        grid.PreviewMouseLeftButtonDown += self.on_grid_mouse_down
        grid.AddHandler(ButtonBase.ClickEvent, RoutedEventHandler(self.on_grid_click), True)
        grid.PreviewKeyDown += self.on_grid_key
        self.Closed += self.on_closed

        self.load(uiapp)   # constructed inside the command -> valid API context
        # family scan after the window is on screen (or straight from the cache)
        self.post(lambda app: self.scan_families(app), u"Looking for CAD inside families...")

    # ---------------------------------------------------------------- basics
    def c(self, name):
        return self.FindName(name)

    def say(self, text):
        self.c("status").Text = text

    def progress(self, done, total):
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

    # ---------------------------------------------------------------- data
    def _add_rows(self, rows):
        for r in rows:
            row = self.table.NewRow()
            row["Sel"] = False
            row["Id"] = str(r["id"])
            row["Kind"] = r["kind"]
            row["File"] = r["file"]
            row["Status"] = r["status"]
            row["Place"] = r["place"]
            row["Where"] = r["where"]
            row["Path"] = r["path"] or r["file"]
            row["View"] = str(r["view"])
            row["TypeId"] = str(r["type_id"])
            row["PinText"] = u"Yes" if r["pinned"] else u""
            self.table.Rows.Add(row)

    def load(self, uiapp, keep_families=True):
        """Runs in API context. Links / imports are read every time (fast);
        family rows come from the session cache."""
        uidoc = uiapp.ActiveUIDocument
        if uidoc is None:
            self.say(u"No active document.")
            return
        self.doc = uidoc.Document
        rows = collect(self.doc)
        if keep_families:
            cached = _FAMILY_CACHE.get(_doc_key(self.doc))
            if cached is not None:
                rows += cached[1]
        self._fill(rows)
        self.summary()

    def _fill(self, rows):
        order = dict((k, i) for i, k in enumerate(KINDS))
        rows = sorted(rows, key=lambda r: (order.get(r["kind"], 9), r["file"].lower(),
                                           r["where"].lower()))
        self.table.BeginLoadData()
        self.table.Rows.Clear()
        self._add_rows(rows)
        self.table.EndLoadData()
        self.apply_filter()

    def scan_families(self, uiapp, force=False):
        """Runs in API context. Uses the cache unless the families changed."""
        import time
        doc = uiapp.ActiveUIDocument.Document
        key = _doc_key(doc)
        finger = _family_fingerprint(doc)
        cached = _FAMILY_CACHE.get(key)
        if cached is not None and not force and cached[0] == finger:
            self.summary(u"Families from the last scan ({}). ".format(cached[2]))
            return
        self.progress(-1, 1)
        fam_rows = scan_placed_families(doc, progress=self.progress)
        _FAMILY_CACHE[key] = (finger, fam_rows, time.strftime("%H:%M"))
        self.progress(0, 0)
        self.load(uiapp)
        if not _import_subcategory_names(doc):
            self.summary(u"No family carries CAD (Object Styles has no Imports in Families). ")

    def summary(self, prefix=u""):
        counts = dict((k, 0) for k in KINDS)
        for r in self.table.Rows:
            counts[r["Kind"]] = counts.get(r["Kind"], 0) + 1
        missing = sum(1 for r in self.table.Rows if r["Status"] == u"Not found")
        text = u"{} link(s) · {} import(s) · {} with no instance · {} famil(ies) with CAD".format(
            counts[u"Link"], counts[u"Import"], counts[u"Not placed"], counts[u"In family"])
        if missing:
            text += u" · {} link(s) not found".format(missing)
        self.say(prefix + text)

    def apply_filter(self):
        parts = []
        kind = self.c("cb_kind").SelectedItem
        if kind and kind != ALL:
            parts.append(u"Kind = '{}'".format(kind))
        text = (self.c("tb_search").Text or u"").strip()
        if text:
            safe = (text.replace(u"'", u"''").replace(u"[", u"[[]")
                    .replace(u"%", u"[%]").replace(u"*", u"[*]"))
            parts.append(u"(File LIKE '%{0}%' OR Where LIKE '%{0}%' OR Path LIKE '%{0}%'"
                         u" OR Place LIKE '%{0}%')".format(safe))
        self.view.RowFilter = u" AND ".join(parts)

    def on_filter(self, sender, e):
        self.apply_filter()

    def tick_visible(self, value):
        for drv in self.view:
            drv.Row["Sel"] = value

    # ---------------------------------------------------------------- multi-tick
    def _ancestor(self, node, cls):
        while node is not None and not isinstance(node, cls):
            try:
                node = VisualTreeHelper.GetParent(node)
            except Exception:
                return None
        return node

    def on_grid_mouse_down(self, sender, e):
        if self._ancestor(e.OriginalSource, CheckBox) is not None:
            self._sel_snapshot = list(self.c("grid").SelectedItems)
        else:
            self._sel_snapshot = []

    def on_grid_click(self, sender, e):
        box = e.OriginalSource
        if not isinstance(box, CheckBox):
            return
        snap, self._sel_snapshot = self._sel_snapshot, []
        if len(snap) < 2 or box.DataContext not in snap:
            return
        for it in snap:
            it.Row["Sel"] = bool(box.IsChecked)
        grid = self.c("grid")
        try:
            grid.SelectedItems.Clear()
            for it in snap:
                grid.SelectedItems.Add(it)
        except Exception:
            pass

    def on_grid_key(self, sender, e):
        if e.Key != Key.Space:
            return
        items = list(self.c("grid").SelectedItems)
        if not items:
            return
        value = not all(it.Row["Sel"] == True for it in items)   # noqa: E712
        for it in items:
            it.Row["Sel"] = value
        e.Handled = True

    # ---------------------------------------------------------------- actions
    def on_double_click(self, sender, e):
        cell = self._ancestor(e.OriginalSource, DataGridCell)
        if cell is None or cell.Column.DisplayIndex == 0:
            return
        try:
            row = cell.DataContext.Row
        except Exception:
            return
        e.Handled = True
        kind, eid, vid = row["Kind"], int(row["Id"]), int(row["View"] or -1)

        def job(uiapp):
            self.say(show_row(uiapp.ActiveUIDocument, kind, eid, vid))
        self.post(job, u"Showing...")

    def on_deep_scan(self, sender, e):
        found = set(int(r["Id"]) for r in self.table.Rows if r["Kind"] == u"In family")
        if not forms.alert(u"Open every loadable family that showed no CAD yet and look inside?\n\n"
                           u"Revit opens the families one by one in the background; "
                           u"this can take a few minutes on a large project.",
                           yes=True, no=True, title=TITLE):
            return

        def job(uiapp):
            doc = uiapp.ActiveUIDocument.Document
            rows, total = deep_scan_families(doc, found, progress=self.progress)
            key = _doc_key(doc)
            cached = _FAMILY_CACHE.get(key)
            if cached is not None:
                _FAMILY_CACHE[key] = (cached[0], cached[1] + rows, cached[2])
            self.table.BeginLoadData()
            self._add_rows(rows)
            self.table.EndLoadData()
            self.progress(0, 0)
            self.apply_filter()
            self.summary(u"Deep scan: {} famil(ies) opened, {} more with CAD. ".format(
                total, len(rows)))
        self.post(job, u"Scanning families...")

    def on_delete(self, sender, e):
        try:
            self.c("grid").CommitEdit()
        except Exception:
            pass
        rows = [r for r in self.table.Rows if r["Sel"] == True]   # noqa: E712
        if not rows:
            self.say(u"Tick the CAD rows to delete first.")
            return
        fam_rows = [r for r in rows if r["Kind"] == u"In family"]
        rows = [r for r in rows if r["Kind"] != u"In family"]
        if not rows:
            self.say(u"CAD inside a family cannot be deleted from here: edit the family.")
            return
        names = [u"{}  ({})".format(r["File"], r["Where"] or r["Place"]) for r in rows]
        listing = u"\n".join(names[:20]) + (u"\n... and {} more".format(len(names) - 20)
                                            if len(names) > 20 else u"")
        msg = u"Delete {} CAD item(s)?\n\n{}\n\n".format(len(rows), listing)
        msg += u"A CAD link or import type with no instance left is removed as well.\n"
        if fam_rows:
            msg += u"{} 'In family' row(s) are skipped (edit those families).\n".format(len(fam_rows))
        msg += u"One Ctrl+Z in Revit brings everything back."
        if not forms.alert(msg, yes=True, no=True, title=TITLE):
            return
        items = [(r["Kind"], int(r["Id"]), int(r["TypeId"] or -1)) for r in rows]

        def job(uiapp):
            n_inst, n_type, failures = delete_rows(uiapp.ActiveUIDocument.Document, items)
            self.load(uiapp)
            if failures:
                forms.alert(u"Some items could not be deleted:\n\n" + u"\n".join(failures[:15]),
                            title=TITLE)
            self.summary(u"Deleted {} instance(s), {} type(s). ".format(n_inst, n_type))
        self.post(job, u"Deleting...")

    def on_closed(self, sender, e):
        global _WINDOW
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
    _WINDOW = CadManager(HOST_APP.uiapp, handler, event)
    _WINDOW.show(modal=False)
