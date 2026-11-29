// Copyright 2026 Example Studio. All Rights Reserved.

using UnrealBuildTool;

public class GoodPlugin : ModuleRules
{
	public GoodPlugin(ReadOnlyTargetRules Target) : base(Target)
	{
		PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;
		PublicDependencyModuleNames.AddRange(new string[] { "Core" });
	}
}
