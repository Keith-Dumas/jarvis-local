# Create and export a 3D model

Open **Home → Start a project → 3D scene → Create scene**. The Dusk Grove starter has four low-poly objects. You can export it immediately or change a copy first.

1. **Find the files.** Open **My builds → Show in folder** for the new `Grove.obj` entry. The Blender project is next to it in the same folder.
2. **Make your changes.** Open `Grove.blend` in Blender, edit it, and save. Pack textures into the file if you use them. Alternatively, change the separate `Grove.obj` mesh by hand or use **Ask JARVIS to edit**. The mesh and the Blender file are independent.
3. **Pick the source.** Choose **Chat → My builds → Export 3D model** on the original scene. Select **Blender scene** for changes saved in Blender or **Edited mesh** for changes to the OBJ.
4. **Choose a file type** and click **Export a copy**. JARVIS reopens the exported file in a fresh Blender scene and reports the number of mesh objects and triangles that imported.
5. **Get the file.** Choose **Find export in My builds → Show in folder**. Each export goes to a fresh `Export-Grove-…` folder. Pick **Another format** to make a second version.

| File type | Use it for | Contents |
|---|---|---|
| GLB | Games and web viewers | A static model with Y up. Supported Blender materials travel inside the file. Cameras, lighting and animation are omitted. |
| OBJ | Other 3D editors | A Z-up triangulated mesh with normals and UVs when present. There is no external material file. |
| STL | A 3D slicer | A single binary mesh with Z up. One Blender unit becomes 1,000 mm. Check dimensions, manifold geometry and support requirements before printing. |

For GLB material details see the [Khronos Blender integration](https://github.com/KhronosGroup/glTF-Blender-IO). A successful import checks that geometry survived conversion. It cannot guarantee material fidelity in every engine or that a mesh is printable.

## Scope and recovery

The exporter accepts the two fixed filenames from a workshop scene copy. Save edits under the original names. Unpack linked libraries into the scene and pack external images before exporting. An OBJ export reads geometry from the selected file alone. Use the Blender source when you need materials.

The exporter runs offline under Bubblewrap. Blender starts with factory preferences, with automatic script execution disabled. Only the selected file is copied into the worker. No personal Blender profile or other workspace files are mounted. The source and export each have a 64 MiB limit and Blender has up to 50 seconds. A busy exporter, missing application, invalid mesh or failed import will leave the original in place. Simplify the model or export it directly in Blender if it exceeds those limits.

## Check the installation

Run from the project directory with Blender and the templates installed.

```sh
JARVIS_TEST_LOCAL_BLENDER=1 PYTHONPATH=tests .venv/bin/python -B -m unittest test_scene_export
```

The test creates a temporary starter copy and checks all six source and preset combinations. On Blender 5.2.6 LTS, Dusk Grove exported and reimported with 128 triangles in every format. GLB and OBJ kept four meshes. STL combined them into one. The GLB exported from the Blender scene included all four materials.
