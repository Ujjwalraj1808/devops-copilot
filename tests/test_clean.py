import pytest

from devops_copilot import clean


@pytest.fixture
def data(tmp_path):
    (tmp_path / "variables").mkdir()
    (tmp_path / "variables" / "product.yml").write_text(
        "prodname_actions: 'GitHub Actions'\nnested: 'Use {% data variables.product.prodname_actions %} now'\n"
    )
    (tmp_path / "reusables" / "actions").mkdir(parents=True)
    (tmp_path / "reusables" / "actions" / "checkout.md").write_text("actions/checkout@v6\n")
    (tmp_path / "reusables" / "actions" / "note.md").write_text(
        "{% ifversion ghes %}GHES only.{% else %}Line one.\nLine two.{% endif %}\n"
    )
    return clean.GitHubData(tmp_path)


def render(text, data):
    return clean.render_github(text, data)


def test_data_variables_and_reusables(data):
    assert render("Use {% data variables.product.prodname_actions %}.", data) == "Use GitHub Actions."
    assert render("- uses: {% data reusables.actions.checkout %}", data) == "- uses: actions/checkout@v6"


def test_data_references_render_recursively(data):
    assert render("{% data variables.product.nested %}", data) == "Use GitHub Actions now"
    assert render("{% data reusables.actions.note %}", data) == "Line one.\nLine two."


def test_indented_data_reference(data):
    out = render("1. Step\n   {% indented_data_reference reusables.actions.note spaces=3 %}", data)
    assert out == "1. Step\n   Line one.\n   Line two."


@pytest.mark.parametrize(
    ("expr", "enabled"),
    [
        ("fpt", True),
        ("ghes", False),
        ("ghec", False),
        ("fpt or ghec", True),
        ("ghec or ghes", False),
        ("not ghes", True),
        ("ghes > 3.10", False),
        ("actions-cache-mode", True),
        ("fpt and ghes", False),
    ],
)
def test_version_enabled(expr, enabled):
    assert clean.version_enabled(expr) is enabled


def test_ifversion_keeps_fpt_branch_only(data):
    assert render("A{% ifversion fpt or ghec %}B{% else %}C{% endif %}D", data) == "ABD"
    assert render("A{% ifversion ghes %}B{% else %}C{% endif %}D", data) == "ACD"
    assert render("A{% ifversion ghes %}B{% elsif fpt %}C{% else %}D{% endif %}E", data) == "ACE"
    assert render("{% ifversion ghes %}x{% endif %}y", data) == "y"


def test_nested_ifversion_and_data_in_skipped_branch(data):
    text = "{% ifversion ghes %}{% ifversion fpt %}no{% endif %}{% data variables.missing.key %}{% endif %}ok"
    assert render(text, data) == "ok"
    text = "{% ifversion fpt %}{% ifversion ghes %}no{% else %}yes{% endif %}{% endif %}"
    assert render(text, data) == "yes"


def test_wrapper_tags_removed_content_kept(data):
    text = "{% raw %}${{ github.sha }}{% endraw %} {% bash %}run{% endbash %}{%- linux %}L{% endlinux -%}"
    assert render(text, data) == "${{ github.sha }} runL"


def test_octicon_and_comment_removed(data):
    assert render('Click {% octicon "gear" aria-label="Settings" %} here', data) == "Click  here"
    assert render("a{% comment %}hidden {% data variables.x.y %}{% endcomment %}b", data) == "ab"


def test_capture_is_substituted_where_used(data):
    text = "{% capture intro %}Stop the runner.{% endcapture %}\n1. {{ intro }}\n2. {{ intro }}"
    assert render(text, data) == "\n1. Stop the runner.\n2. Stop the runner."


def test_actions_expressions_are_kept(data):
    assert render("${{ github.repository }} and {{ secrets.GITHUB_TOKEN }}", data) == (
        "${{ github.repository }} and {{ secrets.GITHUB_TOKEN }}"
    )


def test_unknown_tag_and_unclosed_block_raise(data):
    with pytest.raises(ValueError, match="unhandled"):
        render("{% include foo %}", data)
    with pytest.raises(ValueError, match="unclosed"):
        render("{% ifversion fpt %}x", data)
    with pytest.raises(KeyError):
        render("{% data variables.product.nope %}", data)


def test_render_hugo_inlines_includes_and_strips_shortcodes(tmp_path):
    (tmp_path / "root-errors.md").write_text("Run as root.\n")
    text = (
        '{{< tabs >}}\n{{< tab name="Linux" >}}\nInstall it.\n{{< /tab >}}\n{{< /tabs >}}\n'
        '{{% include "root-errors.md" %}}\nVersion {{% param "min_version" %}} needed.\n'
        '{{< release-date date="2024-01-01" >}}\n'
    )
    assert clean.render_hugo(text, tmp_path) == "\n\nInstall it.\n\n\nRun as root.\nVersion  needed.\n\n"


def test_render_hugo_missing_include_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        clean.render_hugo('{{% include "nope.md" %}}', tmp_path)
