/**
 * V2 表单入口阶段：chooser / 结构化表单 / 导入。
 * 自身是 flex-1 + overflow-y-auto 滚动容器（父级 h-screen overflow-hidden）。
 */
import type { FormSubView } from '../../services/sessionService';
import { V2_PAGE_CLASS } from '../../constants/v2Layout';
import ProjectEntryChooser from '../project-entry/ProjectEntryChooser';
import ImportPrdPanel from '../project-entry/ImportPrdPanel';
import ImportPromptsPanel from '../project-entry/ImportPromptsPanel';
import KnowledgeUploadPanel from './KnowledgeUploadPanel';
import MemorySavePanel from './MemorySavePanel';
import StructuredRequirementsForm, {
  type StructuredRequirementsFormProps,
} from './StructuredRequirementsForm';

export type FormEntryStageProps = {
  formSubView: FormSubView;
  manualPrdInput: string;
  manualApiDocsInput: string;
  actionLocked: boolean;
  sessionId?: string; // 知识库上传关联方案
  onSelectStructured: () => void;
  onSelectImportPrd: () => void;
  onSelectImportPrompts: () => void;
  onManualPrdInputChange: (value: string) => void;
  onManualApiDocsInputChange: (value: string) => void;
  onEnterPrdReview: () => void;
  onStartApiDocs: () => void;
  onEnterPromptsStage: () => void;
  onStartPrompts: () => void;
  onBackToChooser: () => void;
  structuredFormProps: StructuredRequirementsFormProps;
};

export default function FormEntryStage({
  formSubView,
  manualPrdInput,
  manualApiDocsInput,
  actionLocked,
  sessionId,
  onSelectStructured,
  onSelectImportPrd,
  onSelectImportPrompts,
  onManualPrdInputChange,
  onManualApiDocsInputChange,
  onEnterPrdReview,
  onStartApiDocs,
  onEnterPromptsStage,
  onStartPrompts,
  onBackToChooser,
  structuredFormProps,
}: FormEntryStageProps) {
  return (
    // 必须直接挂在 AppV2 的 flex-1 overflow-hidden 下，才能滚轮滑动
    <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
      <main className={`${V2_PAGE_CLASS} space-y-6 py-8 pb-12`}>
        {formSubView === 'chooser' && (
          <ProjectEntryChooser
            onSelectStructured={onSelectStructured}
            onSelectImportPrd={onSelectImportPrd}
            onSelectImportPrompts={onSelectImportPrompts}
          />
        )}

        {formSubView === 'structured' && (
          <>
            <StructuredRequirementsForm {...structuredFormProps} />
            {/* 放在可滚动主内容里，避免打断 flex 滚动链 */}
            <KnowledgeUploadPanel sessionId={sessionId} />
            <MemorySavePanel sessionId={sessionId} />
          </>
        )}

        {formSubView === 'import-prd' && (
          <ImportPrdPanel
            manualPrdInput={manualPrdInput}
            onManualPrdInputChange={onManualPrdInputChange}
            onEnterPrdReview={onEnterPrdReview}
            onStartApiDocs={onStartApiDocs}
            onBack={onBackToChooser}
            actionLocked={actionLocked}
          />
        )}

        {formSubView === 'import-prompts' && (
          <ImportPromptsPanel
            manualPrdInput={manualPrdInput}
            manualApiDocsInput={manualApiDocsInput}
            onManualPrdInputChange={onManualPrdInputChange}
            onManualApiDocsInputChange={onManualApiDocsInputChange}
            onEnterStage={onEnterPromptsStage}
            onStartPrompts={onStartPrompts}
            onBack={onBackToChooser}
            actionLocked={actionLocked}
          />
        )}
      </main>
    </div>
  );
}
