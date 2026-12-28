# -*- coding: utf-8 -*-
"""Vsgn-Utility - Link Visibility.

Hide categories (Matchline, Property Lines, Site ...) in every Revit link shown
in the active view, in one go.

The Revit API cannot tick categories inside a link's <Custom> display settings,
so the tool does the equivalent:
  1. the checked links are set to <By Host View> in the active view
     (View.SetLinkOverrides, Revit 2024.2 and later);
  2. the checked categories are hidden in the active view
     (View.SetCategoryHidden); links on <By Host View> follow it.
Elements of the host model in those categories are hidden too.
Everything runs in one transaction, so one Ctrl+Z undoes it.
"""

import clr
import System

from Autodesk.Revit.DB import (
    FilteredElementCollector, RevitLinkInstance, BuiltInCategory, CategoryType,
    Transaction, ElementId, View, ViewType,
)

from pyrevit import revit, forms, script

from System.Data import DataTable
from System import String, Boolean

try:
    unicode
except NameError:            # CPython engine
    unicode = str

__author__ = "Tu Thanh Nhan"

TITLE = "Vsgn-Utility - Link Visibility"
CONFIG_SECTION = "VsgnAlign"

# Ticked the first time (and remembered afterwards).
DEFAULT_HIDE = ("OST_Matchline", "OST_SiteProperty", "OST_SitePropertyLineSegment",
                "OST_SitePropertyLineSegmentTags", "OST_SitePropertyTags")


def _bic(name):
    try:
        return getattr(BuiltInCategory, name)
    except Exception:
        return None


def _id_int(eid):
    try:
        return eid.Value
    except AttributeError:
        return eid.IntegerValue


def _cat_key(cat):
    """Stable key for a category: BuiltInCategory name when there is one."""
    try:
        bic = cat.BuiltInCategory          # Revit 2023+
        if bic is not None and str(bic) != "INVALID":
            return str(bic)
    except Exception:
        pass
    return u"id:{}".format(_id_int(cat.Id))


def _link_mode(view, link):
    try:
        s = view.GetLinkOverrides(link.Id)
        if s is None:
            return u"By Host View"
        mode = str(s.LinkVisibilityType)
        return {"ByHostView": u"By Host View", "ByLinkView": u"By Linked View",
                "Custom": u"Custom"}.get(mode, mode)
    except Exception:
        return u"?"


def _visible_links(doc, view):
    out = []
    for li in FilteredElementCollector(doc, view.Id).OfClass(RevitLinkInstance):
        try:
            hidden = li.IsHidden(view)
        except Exception:
            hidden = False
        if hidden:
            continue
        name = li.Name or u""
        try:
            ld = li.GetLinkDocument()
            loaded = ld is not None
        except Exception:
            loaded = False
        out.append((li, name, loaded))
    out.sort(key=lambda t: t[1].lower())
    return out


def _view_categories(doc, view):
    """(key, name, type label, category) for annotation and model categories
    the view can hide."""
    rows = []
    for cat in doc.Settings.Categories:
        try:
            ctype = cat.CategoryType
        except Exception:
            continue
        if ctype == CategoryType.Annotation:
            label = u"Annotation"
        elif ctype == CategoryType.Model:
            label = u"Model"
        else:
            continue
        try:
            if not view.CanCategoryBeHidden(cat.Id):
                continue
        except Exception:
            continue
        rows.append((_cat_key(cat), cat.Name, label, cat))
    rows.sort(key=lambda r: (r[2], r[1].lower()))
    return rows


XAML = u"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Vsgn-Utility - Link Visibility" Width="820" Height="600"
        MinWidth="640" MinHeight="420" WindowStartupLocation="CenterScreen"
        ShowInTaskbar="False" FontSize="12" ResizeMode="CanResizeWithGrip">
  <Window.Resources>
    <Style TargetType="Button">
      <Setter Property="Margin" Value="3"/>
      <Setter Property="Padding" Value="10,3"/>
    </Style>
    <Style TargetType="TextBox">
      <Setter Property="Margin" Value="3"/>
      <Setter Property="Height" Value="24"/>
      <Setter Property="VerticalContentAlignment" Value="Center"/>
    </Style>
    <Style TargetType="CheckBox">
      <Setter Property="Margin" Value="6,3"/>
      <Setter Property="VerticalAlignment" Value="Center"/>
    </Style>
  </Window.Resources>
  <Grid Margin="10">
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>
    <TextBlock x:Name="lbl_view" Grid.Row="0" Margin="3,0,3,8" FontWeight="Bold"/>
    <Grid Grid.Row="1">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="*"/><ColumnDefinition Width="12"/><ColumnDefinition Width="*"/>
      </Grid.ColumnDefinitions>
      <DockPanel Grid.Column="0">
        <DockPanel DockPanel.Dock="Top">
          <TextBlock Text="Links in this view" FontWeight="SemiBold" VerticalAlignment="Center" Margin="3"/>
          <StackPanel Orientation="Horizontal" HorizontalAlignment="Right">
            <Button x:Name="btn_link_all" Content="All"/>
            <Button x:Name="btn_link_none" Content="None"/>
          </StackPanel>
        </DockPanel>
        <DataGrid x:Name="grid_links" AutoGenerateColumns="False" CanUserAddRows="False"
                  CanUserDeleteRows="False" HeadersVisibility="Column" Margin="3"
                  GridLinesVisibility="Horizontal" HorizontalGridLinesBrush="#E6E6E6">
          <DataGrid.Columns>
            <DataGridTemplateColumn Header="" Width="30">
              <DataGridTemplateColumn.CellTemplate>
                <DataTemplate>
                  <CheckBox HorizontalAlignment="Center" Margin="0"
                            IsChecked="{Binding Sel, UpdateSourceTrigger=PropertyChanged}"/>
                </DataTemplate>
              </DataGridTemplateColumn.CellTemplate>
            </DataGridTemplateColumn>
            <DataGridTextColumn Header="Link" Width="*" IsReadOnly="True" Binding="{Binding Name}"/>
            <DataGridTextColumn Header="Display now" Width="110" IsReadOnly="True" Binding="{Binding Mode}"/>
          </DataGrid.Columns>
        </DataGrid>
      </DockPanel>
      <DockPanel Grid.Column="2">
        <DockPanel DockPanel.Dock="Top">
          <TextBlock Text="Categories to hide" FontWeight="SemiBold" VerticalAlignment="Center" Margin="3"/>
          <CheckBox x:Name="chk_only_hidden" Content="Ticked only" HorizontalAlignment="Right"/>
        </DockPanel>
        <TextBox x:Name="tb_search" DockPanel.Dock="Top" ToolTip="Search categories"/>
        <DataGrid x:Name="grid_cats" AutoGenerateColumns="False" CanUserAddRows="False"
                  CanUserDeleteRows="False" HeadersVisibility="Column" Margin="3"
                  GridLinesVisibility="Horizontal" HorizontalGridLinesBrush="#E6E6E6">
          <DataGrid.RowStyle>
            <Style TargetType="DataGridRow">
              <Style.Triggers>
                <DataTrigger Binding="{Binding Changed}" Value="True">
                  <Setter Property="Background" Value="#FFF6D8"/>
                </DataTrigger>
              </Style.Triggers>
            </Style>
          </DataGrid.RowStyle>
          <DataGrid.Columns>
            <DataGridTemplateColumn Header="Hide" Width="40">
              <DataGridTemplateColumn.CellTemplate>
                <DataTemplate>
                  <CheckBox HorizontalAlignment="Center" Margin="0"
                            IsChecked="{Binding Hide, UpdateSourceTrigger=PropertyChanged}"/>
                </DataTemplate>
              </DataGridTemplateColumn.CellTemplate>
            </DataGridTemplateColumn>
            <DataGridTextColumn Header="Category" Width="*" IsReadOnly="True" Binding="{Binding Name}"/>
            <DataGridTextColumn Header="Type" Width="80" IsReadOnly="True" Binding="{Binding Kind}"/>
          </DataGrid.Columns>
        </DataGrid>
      </DockPanel>
    </Grid>
    <TextBlock x:Name="note" Grid.Row="2" Margin="3,8,3,4" TextWrapping="Wrap" Foreground="#666666"
               Text="Checked links are set to &lt;By Host View&gt; in this view, then the ticked categories are hidden in this view. Host elements in those categories are hidden too. Untick a category that is hidden now to show it again. One Ctrl+Z undoes everything."/>
    <DockPanel Grid.Row="3">
      <Button x:Name="btn_apply" DockPanel.Dock="Right" Content="Apply to this view" FontWeight="Bold" Padding="16,6"/>
      <Button x:Name="btn_close" DockPanel.Dock="Right" Content="Close"/>
      <TextBlock x:Name="status" VerticalAlignment="Center" Margin="3" Foreground="#555555"/>
    </DockPanel>
  </Grid>
</Window>
"""


class LinkVisibilityWindow(forms.WPFWindow):
    def __init__(self, doc, view, target=None):
        """view: the active view (lists its links); target: the view or view
        template that receives the settings (default: the view itself)."""
        forms.WPFWindow.__init__(self, XAML, literal_string=True)
        self.doc, self.view = doc, view
        self.target = target or view
        self.cfg = script.get_config(CONFIG_SECTION)
        self._links = {}
        self._cats = {}

        if self.target.Id == view.Id:
            self.c("lbl_view").Text = u"Active view: {}".format(view.Name)
        else:
            self.c("lbl_view").Text = u"Active view: {}   ->   applied to view template: {}".format(
                view.Name, self.target.Name)

        self.lt = DataTable("links")
        for col, typ in (("Sel", Boolean), ("Id", String), ("Name", String), ("Mode", String)):
            self.lt.Columns.Add(col, clr.GetClrType(typ))
        for li, name, loaded in _visible_links(doc, view):
            r = self.lt.NewRow()
            r["Sel"] = loaded
            r["Id"] = str(_id_int(li.Id))
            r["Name"] = name if loaded else name + u"  (not loaded)"
            r["Mode"] = _link_mode(self.target, li)
            self.lt.Rows.Add(r)
            self._links[r["Id"]] = li
        self.c("grid_links").ItemsSource = self.lt.DefaultView

        saved = self.cfg.get_option("linkvis_hide", None)
        want = set(saved.split(u";")) if saved else set(DEFAULT_HIDE)
        self.ct = DataTable("cats")
        for col, typ in (("Hide", Boolean), ("Key", String), ("Name", String), ("Kind", String),
                         ("Was", Boolean), ("Changed", Boolean)):
            self.ct.Columns.Add(col, clr.GetClrType(typ))
        for key, name, kind, cat in _view_categories(doc, self.target):
            try:
                was = bool(self.target.GetCategoryHidden(cat.Id))
            except Exception:
                was = False
            r = self.ct.NewRow()
            r["Key"], r["Name"], r["Kind"] = key, name, kind
            r["Was"] = was
            r["Hide"] = was or key in want
            r["Changed"] = r["Hide"] != was
            self.ct.Rows.Add(r)
            self._cats[key] = cat
        self.ct.ColumnChanged += self.on_cat_changed
        self.c("grid_cats").ItemsSource = self.ct.DefaultView

        self.c("btn_link_all").Click += lambda s, e: self.set_links(True)
        self.c("btn_link_none").Click += lambda s, e: self.set_links(False)
        self.c("tb_search").TextChanged += self.on_filter
        self.c("chk_only_hidden").Click += self.on_filter
        self.c("btn_close").Click += lambda s, e: self.Close()
        self.c("btn_apply").Click += self.on_apply
        self.update_status()

    def c(self, name):
        return self.FindName(name)

    def set_links(self, value):
        for r in self.lt.Rows:
            r["Sel"] = value
        self.update_status()

    def on_cat_changed(self, sender, e):
        if e.Column.ColumnName != "Hide":
            return
        r = e.Row
        changed = bool(r["Hide"]) != bool(r["Was"])
        if bool(r["Changed"]) != changed:
            r["Changed"] = changed
        self.update_status()

    def on_filter(self, sender, e):
        parts = []
        text = (self.c("tb_search").Text or u"").strip()
        if text:
            safe = text.replace(u"'", u"''").replace(u"[", u"[[]").replace(u"%", u"[%]").replace(u"*", u"[*]")
            parts.append(u"Name LIKE '%{}%'".format(safe))
        if self.c("chk_only_hidden").IsChecked:
            parts.append(u"Hide = true")
        self.ct.DefaultView.RowFilter = u" AND ".join(parts)

    def update_status(self):
        n_links = sum(1 for r in self.lt.Rows if r["Sel"] == True)   # noqa: E712
        n_hide = sum(1 for r in self.ct.Rows if r["Hide"] == True and r["Was"] != True)  # noqa: E712
        n_show = sum(1 for r in self.ct.Rows if r["Hide"] != True and r["Was"] == True)  # noqa: E712
        text = u"{} link(s) checked · {} categor(ies) to hide".format(n_links, n_hide)
        if n_show:
            text += u" · {} to show again".format(n_show)
        self.c("status").Text = text

    def on_apply(self, sender, e):
        try:
            self.c("grid_cats").CommitEdit()
            self.c("grid_links").CommitEdit()
        except Exception:
            pass
        doc, view = self.doc, self.target
        links = [self._links[r["Id"]] for r in self.lt.Rows if r["Sel"] == True]  # noqa: E712
        cats = [(self._cats[r["Key"]], bool(r["Hide"])) for r in self.ct.Rows
                if bool(r["Hide"]) != bool(r["Was"])]
        if not links and not cats:
            self.c("status").Text = u"Nothing to do."
            return

        can_link = hasattr(view, "SetLinkOverrides")
        if links and not can_link:
            forms.alert(u"This Revit version cannot change a link's display settings from the API "
                        u"(needs Revit 2024.2 or later). Set the links to <By Host View> by hand; "
                        u"the categories are still hidden.", title=TITLE)

        set_links, failed = 0, []
        t = Transaction(doc, u"Vsgn-Utility - Link Visibility")
        t.Start()
        try:
            if can_link and links:
                from Autodesk.Revit.DB import RevitLinkGraphicsSettings, LinkVisibility
                for li in links:
                    try:
                        s = RevitLinkGraphicsSettings()
                        s.LinkVisibilityType = LinkVisibility.ByHostView
                        view.SetLinkOverrides(li.Id, s)
                        set_links += 1
                    except Exception as ex:
                        failed.append(u"{}: {}".format(li.Name, ex))
            n_cat = 0
            for cat, hide in cats:
                try:
                    view.SetCategoryHidden(cat.Id, hide)
                    n_cat += 1
                except Exception as ex:
                    failed.append(u"{}: {}".format(cat.Name, ex))
            t.Commit()
        except Exception:
            if t.HasStarted() and not t.HasEnded():
                t.RollBack()
            raise

        hidden_now = [r["Key"] for r in self.ct.Rows if r["Hide"] == True]  # noqa: E712
        try:
            self.cfg.linkvis_hide = u";".join(hidden_now)
            script.save_config()
        except Exception:
            pass

        msg = u"{} link(s) set to <By Host View>, {} categor(ies) changed.".format(set_links, n_cat)
        if failed:
            forms.alert(msg + u"\n\nNot applied:\n" + u"\n".join(failed[:15]), title=TITLE)
        self.Close()


def _template_controls_vg(tpl):
    """True when the template controls V/G (model, annotation or link settings)."""
    if tpl is None:
        return False
    try:
        from Autodesk.Revit.DB import BuiltInParameter
        free = set(_id_int(i) for i in tpl.GetNonControlledTemplateParameterIds())
        names = ("VIS_GRAPHICS_MODEL", "VIS_GRAPHICS_ANNOTATION", "VIS_GRAPHICS_RVT_LINKS")
        ids = [int(getattr(BuiltInParameter, n)) for n in names if hasattr(BuiltInParameter, n)]
        return any(i not in free for i in ids)
    except Exception:
        return True


def run():
    doc = revit.doc
    view = doc.ActiveView if doc is not None else None
    if view is None or doc.IsFamilyDocument:
        forms.alert(u"Open a project view first.", title=TITLE)
        return
    if isinstance(view, View) and view.ViewType in (ViewType.DrawingSheet, ViewType.Schedule,
                                                    ViewType.ProjectBrowser, ViewType.SystemBrowser):
        forms.alert(u"Open a plan, section, elevation or 3D view (not a sheet or schedule).",
                    title=TITLE)
        return
    target = view
    tid = view.ViewTemplateId
    if tid is not None and tid != ElementId.InvalidElementId and \
            _template_controls_vg(doc.GetElement(tid)):
        tpl = doc.GetElement(tid)
        name = tpl.Name if tpl is not None else u"?"
        if not forms.alert(u"This view uses the view template \"{}\", which controls "
                           u"Visibility/Graphics.\n\nApply the settings to that template? "
                           u"Every view using it will change.".format(name),
                           yes=True, no=True, title=TITLE):
            return
        target = tpl
    LinkVisibilityWindow(doc, view, target).show_dialog()
