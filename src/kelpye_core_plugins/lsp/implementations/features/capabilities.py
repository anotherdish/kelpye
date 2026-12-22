"""The client capabilities ``initialize`` offers: what the features
answer. Dynamic registration is offered only for the methods
``registrations.HONOURED`` keeps; pull diagnostics aren't offered."""

from __future__ import annotations

from lsprotocol import types as lsp

from kelpye.interfaces.text.text import PositionEncoding

OFFERED = (PositionEncoding.UTF32, PositionEncoding.UTF8, PositionEncoding.UTF16)
"""Position encodings offered, preferred first."""

_DOCS = [lsp.MarkupKind.Markdown, lsp.MarkupKind.PlainText]
_SYMBOL_KINDS = lsp.ClientSymbolKindOptions(value_set=list(lsp.SymbolKind))

CLIENT_CAPABILITIES = lsp.ClientCapabilities(
    general=lsp.GeneralClientCapabilities(position_encodings=[lsp.PositionEncodingKind(e.value) for e in OFFERED]),
    window=lsp.WindowClientCapabilities(work_done_progress=True,
                                        show_message=lsp.ShowMessageRequestClientCapabilities()),
    workspace=lsp.WorkspaceClientCapabilities(
        apply_edit=True,
        workspace_edit=lsp.WorkspaceEditClientCapabilities(
            document_changes=True,
            resource_operations=[lsp.ResourceOperationKind.Create, lsp.ResourceOperationKind.Rename,
                                 lsp.ResourceOperationKind.Delete],
            failure_handling=lsp.FailureHandlingKind.Abort),
        configuration=True,
        workspace_folders=True,
        did_change_configuration=lsp.DidChangeConfigurationClientCapabilities(dynamic_registration=False),
        symbol=lsp.WorkspaceSymbolClientCapabilities(dynamic_registration=True, symbol_kind=_SYMBOL_KINDS),
        file_operations=lsp.FileOperationClientCapabilities(dynamic_registration=False, will_rename=True,
                                                            did_rename=True),
        execute_command=lsp.ExecuteCommandClientCapabilities(dynamic_registration=True),
    ),
    text_document=lsp.TextDocumentClientCapabilities(
        synchronization=lsp.TextDocumentSyncClientCapabilities(dynamic_registration=False, did_save=True),
        hover=lsp.HoverClientCapabilities(dynamic_registration=True, content_format=_DOCS),
        definition=lsp.DefinitionClientCapabilities(dynamic_registration=True, link_support=True),
        declaration=lsp.DeclarationClientCapabilities(dynamic_registration=True, link_support=True),
        type_definition=lsp.TypeDefinitionClientCapabilities(dynamic_registration=True, link_support=True),
        implementation=lsp.ImplementationClientCapabilities(dynamic_registration=True, link_support=True),
        references=lsp.ReferenceClientCapabilities(dynamic_registration=True),
        document_symbol=lsp.DocumentSymbolClientCapabilities(
            dynamic_registration=True, symbol_kind=_SYMBOL_KINDS, hierarchical_document_symbol_support=True),
        rename=lsp.RenameClientCapabilities(dynamic_registration=True, prepare_support=True),
        code_action=lsp.CodeActionClientCapabilities(
            dynamic_registration=True,
            code_action_literal_support=lsp.ClientCodeActionLiteralOptions(
                code_action_kind=lsp.ClientCodeActionKindOptions(
                    value_set=[k for k in lsp.CodeActionKind if k is not lsp.CodeActionKind.Notebook])),
            resolve_support=lsp.ClientCodeActionResolveOptions(properties=["edit", "command"]),
            data_support=True,
            is_preferred_support=True,
            disabled_support=True),
        formatting=lsp.DocumentFormattingClientCapabilities(dynamic_registration=True),
        range_formatting=lsp.DocumentRangeFormattingClientCapabilities(dynamic_registration=True),
        completion=lsp.CompletionClientCapabilities(
            dynamic_registration=True,
            completion_item=lsp.ClientCompletionItemOptions(
                snippet_support=False,
                insert_replace_support=True,
                label_details_support=True,
                documentation_format=_DOCS,
                deprecated_support=True,
                tag_support=lsp.CompletionItemTagOptions(value_set=[lsp.CompletionItemTag.Deprecated]),
                resolve_support=lsp.ClientCompletionItemResolveOptions(
                    properties=["documentation", "detail", "additionalTextEdits"])),
            completion_list=lsp.CompletionListCapabilities(item_defaults=["editRange", "insertTextFormat", "data"]),
            context_support=True),
        publish_diagnostics=lsp.PublishDiagnosticsClientCapabilities(
            related_information=True,
            version_support=True,
            data_support=True,
            tag_support=lsp.ClientDiagnosticsTagOptions(
                value_set=[lsp.DiagnosticTag.Unnecessary, lsp.DiagnosticTag.Deprecated])),
    ),
)
